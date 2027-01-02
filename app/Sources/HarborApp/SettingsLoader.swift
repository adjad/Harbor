import AppKit
import Combine
import CryptoKit
import Security
import ServiceManagement
import SwiftUI

// What the notch's settings sections (NotchSettings/) read and write: SettingsLoader,
// the cloud key stores behind it and the provider presets. The sections are the views.

extension Notification.Name {
    /// Settings › Advanced's chat debug log Export: AppDelegate writes every chat since Harbor opened.
    static let harborExportDebugLog = Notification.Name("HarborExportDebugLog")
}

private enum CloudCredentialError: LocalizedError {
    case invalidKey
    case storage

    var errorDescription: String? {
        switch self {
        case .invalidKey: return "Enter a valid API key without spaces or line breaks."
        case .storage: return "Harbor could not save the API key in macOS Keychain."
        }
    }
}

/// Provider keys never enter YAML, URL requests to Harbor, logs, or debug exports.
/// The account name binds each key to its normalized HTTPS origin, matching the
/// backend's provider_credentials.keychain_account contract.
private enum CloudCredentialStore {
    #if HARBOR_SETTINGS_QA
    static let service = "com.harbor.settings-qa.inference"
    #else
    static let service = "com.harbor.inference"
    #endif

    static func normalizedBaseURL(_ raw: String) -> String {
        var value = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while value.hasSuffix("/") { value.removeLast() }
        return value
    }

    static func account(name: String, baseURL: String) -> String {
        let digest = SHA256.hash(data: Data(normalizedBaseURL(baseURL).utf8))
            .map { String(format: "%02x", $0) }.joined()
        return "\(name):\(digest)"
    }

    private static func query(name: String, baseURL: String) -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account(name: name, baseURL: baseURL),
        ]
    }

    private static func write(_ data: Data, name: String, baseURL: String) throws {
        do {
            try PlatformCredentialStore.saveGenericPassword(
                data,
                service: service,
                account: account(name: name, baseURL: baseURL),
                label: "Harbor cloud inference key")
        } catch {
            throw CloudCredentialError.storage
        }
    }

    static func save(_ secret: String, name: String, baseURL: String) throws {
        guard !secret.isEmpty, secret.utf8.count <= 4096,
              secret.unicodeScalars.allSatisfy({ $0.value >= 33 && $0.value <= 126 })
        else { throw CloudCredentialError.invalidKey }
        #if HARBOR_SETTINGS_QA
        try SettingsQAEnvironment.saveCredential(secret, account: account(name: name, baseURL: baseURL))
        #else
        try write(Data(secret.utf8), name: name, baseURL: baseURL)
        #endif
    }

    static func remove(name: String, baseURL: String) throws {
        #if HARBOR_SETTINGS_QA
        try SettingsQAEnvironment.removeCredential(account: account(name: name, baseURL: baseURL))
        #else
        let status = PlatformCredentialStore.removeGenericPassword(
            service: service, account: account(name: name, baseURL: baseURL))
        guard status == errSecSuccess || status == errSecItemNotFound else {
            throw CloudCredentialError.storage
        }
        #endif
    }
}

/// Stores only Keychain lookup metadata, never a provider secret. This lets a
/// later Settings refresh reconcile an operation whose HTTP response was lost.
private struct PendingCloudCredential {
    let mode: String
    let staged: Bool
    let name: String
    let baseURL: String
    let previousName: String
    let previousBaseURL: String
    let provider: String
    let apiPrefix: String
    let modelID: String
    let contextWindow: Int
    let roles: [String]
    let superModelEnabled: Bool

    private static let modeKey = "HarborPendingCloudCredentialMode"
    private static let stagedKey = "HarborPendingCloudCredentialWasStaged"
    private static let nameKey = "HarborPendingCloudCredentialName"
    private static let baseKey = "HarborPendingCloudCredentialBaseURL"
    private static let previousNameKey = "HarborPendingCloudPreviousCredentialName"
    private static let previousBaseKey = "HarborPendingCloudPreviousBaseURL"
    private static let providerKey = "HarborPendingCloudProvider"
    private static let apiPrefixKey = "HarborPendingCloudAPIPrefix"
    private static let modelKey = "HarborPendingCloudModelID"
    private static let contextKey = "HarborPendingCloudContextWindow"
    private static let rolesKey = "HarborPendingCloudRoles"
    private static let superModelKey = "HarborPendingCloudSuperModel"

    #if HARBOR_SETTINGS_QA
    private static var defaults: FixturePendingStore { SettingsQAEnvironment.pendingStore }
    #else
    private static var defaults: UserDefaults { .standard }
    #endif

    static func load() -> PendingCloudCredential? {
        let defaults = defaults
        guard let name = defaults.string(forKey: nameKey),
              let baseURL = defaults.string(forKey: baseKey) else { return nil }
        return PendingCloudCredential(
            mode: defaults.string(forKey: modeKey) ?? "connect",
            staged: defaults.bool(forKey: stagedKey),
            name: name,
            baseURL: baseURL,
            previousName: defaults.string(forKey: previousNameKey) ?? "",
            previousBaseURL: defaults.string(forKey: previousBaseKey) ?? "",
            provider: defaults.string(forKey: providerKey) ?? "",
            apiPrefix: defaults.string(forKey: apiPrefixKey) ?? "",
            modelID: defaults.string(forKey: modelKey) ?? "",
            contextWindow: defaults.integer(forKey: contextKey),
            roles: defaults.stringArray(forKey: rolesKey) ?? [],
            superModelEnabled: defaults.bool(forKey: superModelKey))
    }

    func save() {
        let defaults = Self.defaults
        defaults.set(mode, forKey: Self.modeKey)
        defaults.set(staged, forKey: Self.stagedKey)
        defaults.set(name, forKey: Self.nameKey)
        defaults.set(baseURL, forKey: Self.baseKey)
        defaults.set(previousName, forKey: Self.previousNameKey)
        defaults.set(previousBaseURL, forKey: Self.previousBaseKey)
        defaults.set(provider, forKey: Self.providerKey)
        defaults.set(apiPrefix, forKey: Self.apiPrefixKey)
        defaults.set(modelID, forKey: Self.modelKey)
        defaults.set(contextWindow, forKey: Self.contextKey)
        defaults.set(roles, forKey: Self.rolesKey)
        defaults.set(superModelEnabled, forKey: Self.superModelKey)
    }

    static func clear() {
        let defaults = defaults
        [modeKey, stagedKey, nameKey, baseKey, previousNameKey, previousBaseKey,
         providerKey, apiPrefixKey, modelKey, contextKey, rolesKey, superModelKey].forEach {
            defaults.removeObject(forKey: $0)
        }
    }
}

struct CloudProviderPreset: Identifiable {
    let id: String
    let label: String
    let provider: String
    let baseURL: String
    let apiPrefix: String
    let defaultModelID: String
}

private enum CloudSettingsError: LocalizedError {
    case message(String)
    case http(statusCode: Int, detail: String)
    var errorDescription: String? {
        switch self {
        case let .message(value): return value
        case let .http(_, detail): return detail
        }
    }
}

private enum SettingsResponseError: LocalizedError {
    case invalid
    var errorDescription: String? {
        "Harbor returned an incomplete settings response. Refresh models to confirm the saved state."
    }
}

/// `@Published` that stays quiet when a write leaves the value as it was.
/// Settings re-reads every row from the service as it opens and as each section
/// appears; nearly all of those answers match what is shown, and with plain
/// `@Published` each one still redrew the open section and the notch around it.
@propertyWrapper
struct PublishedIfChanged<Value: Equatable> {
    private var value: Value
    /// `$name`: the value now, then each change, as `@Published`'s does.
    private let subject: CurrentValueSubject<Value, Never>

    init(wrappedValue: Value) {
        value = wrappedValue
        subject = CurrentValueSubject(wrappedValue)
    }

    var projectedValue: AnyPublisher<Value, Never> { subject.eraseToAnyPublisher() }

    @available(*, unavailable, message: "Only for properties of an ObservableObject class")
    var wrappedValue: Value {
        get { fatalError() }
        set { fatalError() }
    }

    static subscript<Owner: ObservableObject>(
        _enclosingInstance owner: Owner,
        wrapped wrappedKeyPath: ReferenceWritableKeyPath<Owner, Value>,
        storage storageKeyPath: ReferenceWritableKeyPath<Owner, Self>
    ) -> Value where Owner.ObjectWillChangePublisher == ObservableObjectPublisher {
        get { owner[keyPath: storageKeyPath].value }
        set {
            guard owner[keyPath: storageKeyPath].value != newValue else { return }
            owner.objectWillChange.send()
            owner[keyPath: storageKeyPath].value = newValue
            owner[keyPath: storageKeyPath].subject.send(newValue)
        }
    }
}

@MainActor
final class SettingsLoader: ObservableObject {
    /// Declared, not synthesized: with no `@Published` left, the synthesized one
    /// is not guaranteed to be the same publisher from one read to the next.
    let objectWillChange = ObservableObjectPublisher()

    private typealias LocalSavedBinding = SettingsResponseValidator.LocalBinding

    struct LocalQualificationCheck: Identifiable, Equatable {
        let id: String
        let label: String
        let ok: Bool
        let detail: String
        let required: Bool
    }

    struct LocalQualification: Equatable {
        let qualified: Bool
        let effectiveContext: Int
        let hint: String
        let checks: [LocalQualificationCheck]
    }

    @PublishedIfChanged var installed: [String] = []
    @PublishedIfChanged var roles: [String: String] = [:]
    @PublishedIfChanged var saving = false
    /// Set when the service didn't save the last model pick, so its menu went back.
    @PublishedIfChanged private(set) var roleSaveProblem: String?
    // Full access as the service last confirmed it; nil until confirmed or
    // when a read or write couldn't be confirmed. Never shown as "off" while nil.
    // This is Harbor's one Full access source: the notch's settings and the
    // Harbor window's composer both read and write it through this loader.
    @PublishedIfChanged private(set) var fullAccess: Bool?
    @PublishedIfChanged private(set) var fullAccessPending = false
    /// Set when the service applied the last change but couldn't save it, so it
    /// will go back at the next restart (#409 audit: the 500 was never shown).
    @PublishedIfChanged private(set) var fullAccessSaveProblem: String?
    /// The standing Always allow / Always block rules (GET /permissions). Nil
    /// until read and when a read failed: never shown as "no rules" then.
    @PublishedIfChanged private(set) var standingRules: [StandingRule]?
    @PublishedIfChanged private(set) var standingRulesAsked = false
    @PublishedIfChanged private(set) var standingRulesBusy = false
    @PublishedIfChanged private(set) var standingRulesStatus: String?
    @PublishedIfChanged private(set) var saveWhenAway: Bool?
    @PublishedIfChanged private(set) var saveWhenAwayPending = false
    /// "Read new attachments in the background" as the service last confirmed it; nil
    /// until confirmed, never shown as off while nil.
    @PublishedIfChanged private(set) var attachmentBackground: HarborClient.AttachmentBackground?
    @PublishedIfChanged private(set) var attachmentBackgroundPending = false
    /// "Mark mail drafted by Harbor" as the service last confirmed it; nil until confirmed,
    /// never shown as off while nil.
    @PublishedIfChanged private(set) var mailDraftedLine: Bool?
    @PublishedIfChanged private(set) var mailDraftedLinePending = false
    /// False when the service says Save power caps nothing on this engine (the
    /// person's own oMLX app, or a remote-only setup). Nil when it didn't say.
    @PublishedIfChanged private(set) var saveWhenAwayApplies: Bool?
    @PublishedIfChanged private(set) var saveMemory: Bool?
    @PublishedIfChanged private(set) var saveMemoryPending = false
    @PublishedIfChanged private(set) var saveMemoryDetail: SaveMemoryDetail?
    // The Daily Summary's morning and evening hours, as the service confirmed them.
    @PublishedIfChanged private(set) var briefTimes: HarborClient.BriefTimes?
    @PublishedIfChanged private(set) var briefTimesPending = false
    @PublishedIfChanged var idleMinutes: Double = 5
    /// Set when the service didn't confirm the last Auto-unload change, so the
    /// row went back to what the service last confirmed.
    @PublishedIfChanged private(set) var idleSaveProblem: String?
    private var confirmedIdleMinutes: Double = 5
    private var idleSaveGeneration = 0
    /// "Human-sounding replies" as the service last confirmed it; nil until confirmed
    /// and when a read or write couldn't be, never shown as off while nil.
    @PublishedIfChanged private(set) var humanizerEnabled: Bool?
    @PublishedIfChanged private(set) var humanizerPending = false
    @PublishedIfChanged var useLogEnabled = true
    @PublishedIfChanged var useLogBytes = 0
    /// True once Google is linked or set up: the log then keeps only a count (older services omit it).
    @PublishedIfChanged var useLogGooglePaused = false
    @PublishedIfChanged var useLogStatus: String?
    /// "Gemini handles everything" (Advanced): a Gemini API connection exists to run
    /// it on, whether it is saved on, and a switch in flight or its last problem.
    @PublishedIfChanged var geminiEverythingAvailable = false
    @PublishedIfChanged var geminiEverythingEnabled = false
    /// The service has answered at least once; until then the switch is not shown as off.
    @PublishedIfChanged private(set) var geminiEverythingKnown = false
    @PublishedIfChanged var geminiEverythingBusy = false
    @PublishedIfChanged var geminiEverythingProblem: String?
    /// A cloud role or Super Model is on: those requests use the cloud provider even
    /// while the switch is off, so the Off caption must not say everything stays here.
    @PublishedIfChanged var geminiCloudRolesOn = false
    @PublishedIfChanged var behaviorEnabled: Bool? = nil
    @PublishedIfChanged var behaviorChanging = false
    @PublishedIfChanged var behaviorStatus: String?
    @PublishedIfChanged var behaviorRemote = false
    @PublishedIfChanged var behaviorPhraser = true
    private var behaviorControlEpoch: String?
    private var behaviorRequestGeneration: UInt64 = 0
    @PublishedIfChanged var behaviorForgetStatus: String?
    @PublishedIfChanged var cloudPreset = "openrouter"
    @PublishedIfChanged var cloudBaseURL = "https://openrouter.ai"
    @PublishedIfChanged var cloudAPIPrefix = "/api/v1"
    @PublishedIfChanged var cloudModelID = ""
    @PublishedIfChanged var cloudContextWindow = 16_384
    @PublishedIfChanged var cloudAPIKey = ""
    @PublishedIfChanged var cloudRoles: Set<String> = []
    @PublishedIfChanged var savedCloudRoles: Set<String> = []
    @PublishedIfChanged var cloudStateUnknown = true
    @PublishedIfChanged var cloudTestOutcomeUnknown = false
    @PublishedIfChanged var superModelEnabled = false
    /// Live status of the on-device `laya-coreml` privacy router: "ready", "warming", "unavailable", or "not_loaded".
    @PublishedIfChanged var superModelRouterStatus = "not_loaded"
    @PublishedIfChanged var cloudConnected = false
    @PublishedIfChanged var cloudSaving = false
    @PublishedIfChanged var cloudStatus = "Checking cloud settings…"
    @PublishedIfChanged var localProviderBaseURL = "http://127.0.0.1:11434"
    /// Preferred loopback address discovered from `/setup/status.engines` (e.g. Ollama :11434
    /// or LM Studio :1234) so unconnected local-app setup never stalls on hardcoded :8767.
    private var preferredDetectedLocalURL: String?
    private var preferredDetectedLocalModels: [String] = []
    /// All text roles a qualified external local app can serve to replace Harbor's download.
    static let localProviderAllTextRoles: Set<String> = ["fast", "general", "coding", "reasoning", "agent"]
    @PublishedIfChanged var localProviderAPIPrefix = "/v1"
    @PublishedIfChanged var localProviderModelID = ""
    @PublishedIfChanged var localProviderContextWindow = 8_192
    @PublishedIfChanged var localProviderModels: [String] = []
    @PublishedIfChanged var localProviderRoles: Set<String> = ["reasoning"]
    @PublishedIfChanged var localProviderConnected = false
    @PublishedIfChanged var localProviderActive = false
    @PublishedIfChanged var localProviderSavedAssigned = false
    /// The local app's roles from its last saved reply, kept while Super Model pauses it.
    /// Not `localProviderRoles`, which the Local app page's toggles edit before a save.
    @PublishedIfChanged private(set) var savedLocalProviderRoles: Set<String> = []
    @PublishedIfChanged var localProviderStateUnknown = true
    @PublishedIfChanged var localProviderSaving = false
    @PublishedIfChanged var localProviderToolsQualified = false
    @PublishedIfChanged var localProviderQualifiedContext = 0
    @PublishedIfChanged var localProviderTesting = false
    @PublishedIfChanged var localProviderQualification: LocalQualification?
    @PublishedIfChanged var localProviderStatus = "Checking local connection…"
    private var savedLocalBinding: LocalSavedBinding?
    var localProviderDisplayStatus: String {
        if localProviderStateUnknown {
            return "Status unknown"
        }
        if localProviderConnected && !localProviderSavedAssigned {
            return "Connected; not assigned"
        }
        if localProviderConnected && !localProviderActive {
            return "Paused by Super Model"
        }
        return localProviderStatus
    }
    private var savedCloudBaseURL = ""
    private var savedCloudCredentialName = "cloud"

    let cloudPresets = [
        CloudProviderPreset(id: "openrouter", label: "OpenRouter", provider: "openrouter",
                            baseURL: "https://openrouter.ai", apiPrefix: "/api/v1",
                            defaultModelID: "anthropic/claude-sonnet-4"),
        // The Gemini API's own provider: pinned by the service to Google's origin and
        // prefix, and its tool steps carry their thought signatures back.
        CloudProviderPreset(id: "gemini", label: "Gemini API", provider: "gemini",
                            baseURL: "https://generativelanguage.googleapis.com", apiPrefix: "/v1beta/openai",
                            defaultModelID: "gemini-2.5-flash"),
        CloudProviderPreset(id: "openai", label: "OpenAI", provider: "openai-compatible",
                            baseURL: "https://api.openai.com", apiPrefix: "/v1",
                            defaultModelID: "gpt-4.1"),
        CloudProviderPreset(id: "anthropic", label: "Anthropic", provider: "openai-compatible",
                            baseURL: "https://api.anthropic.com", apiPrefix: "/v1",
                            defaultModelID: "claude-sonnet-4-20250514"),
        CloudProviderPreset(id: "custom", label: "OpenAI-compatible", provider: "openai-compatible",
                            baseURL: "", apiPrefix: "/v1",
                            defaultModelID: ""),
    ]
    // No "Everything" option: running all of Harbor (Ask, Brief, mail sync,
    // memory, tool results) on the cloud model is too wide for one checkbox.
    // The backend still honours `everything` set in config by hand; the
    // caption below then says so, and Disconnect returns to local models.
    let cloudRoleOptions = [
        (id: "reasoning", label: "Reasoning"),
        (id: "coding", label: "Coding"),
        (id: "research", label: "Research"),
    ]

    private let client = HarborClient()

    func label(_ r: String) -> String {
        ["fast": "Fast & routing", "coding": "Coding", "reasoning": "Reasoning",
         "general": "General & agentic", "research": "Research"][r] ?? r
    }
    func desc(_ r: String) -> String {
        ["fast": "Quick replies, picks the expert", "coding": "Writing and fixing code",
         "reasoning": "Multi-step thinking, planning", "general": "Everything else, tool use",
         "research": "Harbor Research's plan/query/extraction/synthesis calls"][r] ?? ""
    }

    /// A role's menu: chat models only (RoleModelChoices), never the embedder or
    /// the reranker, plus whatever the role has saved so the menu can show it.
    func modelChoices(for role: String) -> [String] {
        RoleModelChoices.choices(installed: installed, roles: roles, keeping: selectedModel(for: role))
    }

    /// A menu's models: every chat model the engine lists, the Coding menu's suggestions first.
    func modelChoices(for group: ModelUseGroups.Group) -> [String] {
        ModelUseGroups.choices(group, installed: installed, roles: roles,
                               keeping: selectedModel(for: group.primary))
    }

    /// The menu's role runs on the connected local app (Agent follows General use), even
    /// while Super Model pauses it.
    func groupOnLocalApp(_ group: ModelUseGroups.Group) -> Bool {
        ModelUseGroups.onLocalApp(group, localAppRoles: savedLocalProviderRoles)
    }

    /// One pick moves every role in the menu, in one save. Roles bound to the cloud or to a
    /// connected app keep that binding, also while Super Model pauses the app.
    func setGroup(_ group: ModelUseGroups.Group, _ model: String) {
        let keep = savedCloudRoles.union(savedLocalProviderRoles)
        let assignments = ModelUseGroups.assignments(group, model: model, keep: keep)
        let previous = assignments.keys.reduce(into: [String: String?]()) { $0[$1] = roles[$1] }
        for (role, value) in assignments { roles[role] = value }
        roleSaveProblem = nil
        saving = true
        Task {
            await PendingConfigWrites.shared.begin()
            var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("config"))
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["roles": assignments])
            var saved = false
            if let (data, response) = try? await URLSession.shared.data(for: req),
               let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
               let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                saved = object["ok"] as? Bool == true
            }
            // Not saved: the menu goes back, unless a later pick or a refresh replaced it.
            if !saved, self.roles[group.primary] == model {
                for (role, value) in previous { self.roles[role] = value }
                self.roleSaveProblem = RoleModelChoices.saveProblem
            }
            self.saving = false
            await PendingConfigWrites.shared.end()
            NotificationCenter.default.post(name: .harborInferenceConfigurationChanged, object: nil)
        }
    }

    func selectedModel(for role: String) -> String {
        if role == "research", roles["research"] == nil {
            // No explicit override yet — show what it actually resolves to
            // at runtime (the coding model) rather than an unrelated model
            // that would look "selected" without being true until touched.
            return selectedModel(for: "coding")
        }
        return roles[role] ?? (installed.isEmpty ? RoleModelChoices.fallbackRoles[role] : nil)
            ?? RoleModelChoices.choices(installed: installed, roles: roles).first ?? ""
    }

    func savedModelLabel(for role: String) -> String {
        guard let model = roles[role], !model.isEmpty else { return "Model unknown" }
        return OverlayModel.abbrev(model)
    }

    /// Writes a published value only when it differs. Every write to a @Published
    /// property, even of the same value, tells each observing view to redraw, and the
    /// refreshes below run on every settings open and tab switch with mostly unchanged
    /// answers: unguarded, each of their writes redrew every open section again.
    private func setIfChanged<T: Equatable>(_ keyPath: ReferenceWritableKeyPath<SettingsLoader, T>, _ value: T) {
        if self[keyPath: keyPath] != value { self[keyPath: keyPath] = value }
    }

    func refresh() {
        Task {
            let m = await client.models()
            self.setIfChanged(\.installed, m.installed)
            self.setIfChanged(\.roles, m.roles)
            await self.refreshFullAccess()
            // No answer leaves the row as it is, never at a made-up number.
            if let idle = await SettingsLoader.idleTimeoutReply() {
                self.setIfChanged(\.idleMinutes, idle)
                self.confirmedIdleMinutes = idle
            }
            await self.refreshHumanizer()
            await self.refreshUseLog()
            await self.refreshBehavior()
            await self.refreshAttachmentBackground()
            await self.refreshMailDraftedLine()
            await self.refreshCloud()
            await self.refreshLocalProvider()
            await self.refreshGeminiEverything()
        }
    }

    @discardableResult
    func refreshLocalProvider() async -> Bool {
        guard let object = try? await request("GET", path: "inference/local-provider") else {
            setIfChanged(\.localProviderStateUnknown, true)
            setIfChanged(\.localProviderStatus, "Harbor could not confirm local inference status. Use Refresh models to retry.")
            return false
        }
        applyLocalProviderState(object)
        return true
    }

    /// Prefills the local app form with the best detected external local engine from
    /// `/setup/status.engines` (e.g. Ollama on 11434 or LM Studio on 1234) when nothing
    /// is connected yet, instead of leaving hardcoded `http://127.0.0.1:8767`.
    func prefillDetectedLocalProvider(from engines: [SetupStatus.Engine], selectAllTextRoles: Bool = false) {
        let external = engines.filter { $0.id != "omlx" && $0.port != nil }
        let picked = external.first(where: { $0.running })
            ?? external.first(where: { $0.id == "ollama" })
            ?? external.first(where: { $0.id == "lmstudio" })
            ?? external.first
        let candidateURL = picked?.port.map { "http://127.0.0.1:\($0)" } ?? "http://127.0.0.1:11434"
        preferredDetectedLocalURL = candidateURL
        preferredDetectedLocalModels = picked?.modelIds ?? []
        if !localProviderConnected {
            if localProviderBaseURL.isEmpty
                || localProviderBaseURL == "http://127.0.0.1:8767"
                || localProviderBaseURL == "http://127.0.0.1:11434" {
                localProviderBaseURL = candidateURL
            }
            if localProviderModels.isEmpty && !preferredDetectedLocalModels.isEmpty {
                localProviderModels = preferredDetectedLocalModels
            }
            if localProviderModelID.isEmpty, let first = preferredDetectedLocalModels.first {
                localProviderModelID = first
            }
            if selectAllTextRoles {
                localProviderRoles = Self.localProviderAllTextRoles
            }
        }
    }

    /// Queries `/setup/status` for detected external local engines (Ollama, LM Studio, etc.)
    /// and prefills the Local app fields when unconnected and still at a default address.
    func prefillDetectedLocalProvider(selectAllTextRoles: Bool = false) async {
        guard !localProviderConnected else { return }
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("setup/status"))
        req.timeoutInterval = 8
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              let http = response as? HTTPURLResponse,
              (200..<300).contains(http.statusCode) else { return }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let status = try? decoder.decode(SetupStatus.self, from: data) else { return }
        prefillDetectedLocalProvider(from: status.engines, selectAllTextRoles: selectAllTextRoles)
    }

    private func applyLocalProviderState(_ object: [String: Any]) {
        let connected = object["enabled"] as? Bool ?? false
        setIfChanged(\.localProviderConnected, connected)
        setIfChanged(\.localProviderActive, object["active"] as? Bool ?? false)
        let serverURL = object["base_url"] as? String ?? localProviderBaseURL
        if connected || serverURL != "http://127.0.0.1:8767" {
            setIfChanged(\.localProviderBaseURL, serverURL)
        } else {
            setIfChanged(\.localProviderBaseURL, preferredDetectedLocalURL ?? "http://127.0.0.1:11434")
        }
        setIfChanged(\.localProviderAPIPrefix, object["api_prefix"] as? String ?? localProviderAPIPrefix)
        let serverModel = object["model_id"] as? String ?? localProviderModelID
        if connected || !serverModel.isEmpty {
            setIfChanged(\.localProviderModelID, serverModel)
        } else if localProviderModelID.isEmpty, let first = preferredDetectedLocalModels.first {
            setIfChanged(\.localProviderModelID, first)
        }
        setIfChanged(\.localProviderContextWindow,
            SettingsResponseValidator.contextValue(object["context_window"], minimum: 512) ?? localProviderContextWindow)
        let savedRoles = Set(object["roles"] as? [String] ?? [])
        setIfChanged(\.localProviderSavedAssigned, localProviderConnected && !savedRoles.isEmpty)
        setIfChanged(\.savedLocalProviderRoles, ModelUseGroups.localAppRoles(connected: localProviderConnected,
                                                                    saved: savedRoles))
        savedLocalBinding = SettingsResponseValidator.localBinding(object)
        setIfChanged(\.localProviderToolsQualified, localProviderConnected
            && SettingsResponseValidator.toolQualificationContext(object) != nil)
        setIfChanged(\.localProviderQualifiedContext, SettingsResponseValidator.contextValue(object["qualified_context"]) ?? 0)
        setIfChanged(\.localProviderStateUnknown, false)
        if connected {
            setIfChanged(\.localProviderRoles, savedRoles)
        } else if localProviderRoles.isEmpty {
            setIfChanged(\.localProviderRoles, ["reasoning"])
        }
        setIfChanged(\.localProviderStatus, !localProviderConnected ? "Not connected"
            : localProviderSavedAssigned
            ? (localProviderToolsQualified
               ? "Tools verified at \(localProviderQualifiedContext.formatted()) tokens"
               : "Configured; use Test & Save to recheck")
            : "Choose what to use it for, then Test & Save")
    }

    private func matchesLocalProviderState(_ object: [String: Any],
                                           baseURL: String, apiPrefix: String,
                                           modelID: String, contextWindow: Int,
                                           roles: Set<String>) -> Bool {
        SettingsResponseValidator.localProviderMatches(object, requested: LocalSavedBinding(
            baseURL: baseURL, apiPrefix: apiPrefix, modelID: modelID,
            contextWindow: contextWindow, roles: roles))
    }

    private static let localToolRoles: Set<String> = ["agent", "coding"]

    func discoverLocalProviderModels() {
        localProviderSaving = true
        localProviderStatus = "Looking for models…"
        Task {
            await PendingConfigWrites.shared.begin()
            do {
                let object = try await request("POST", path: "inference/local-provider/probe",
                                               body: ["base_url": localProviderBaseURL,
                                                      "api_prefix": localProviderAPIPrefix])
                localProviderModels = object["models"] as? [String] ?? []
                if !localProviderModels.contains(localProviderModelID) {
                    localProviderModelID = localProviderModels.first ?? ""
                }
                localProviderStatus = localProviderModels.isEmpty
                    ? "The app is reachable but reports no models"
                    : "Found \(localProviderModels.count) model(s)"
            } catch {
                localProviderStatus = error.localizedDescription
            }
            localProviderSaving = false
            await PendingConfigWrites.shared.end()
        }
    }

    func connectLocalProvider() {
        let origin = CloudCredentialStore.normalizedBaseURL(localProviderBaseURL)
        let prefix = localProviderAPIPrefix
        let model = localProviderModelID.trimmingCharacters(in: .whitespacesAndNewlines)
        let window = localProviderContextWindow
        let requestedRoles = localProviderRoles
        let needsTools = !requestedRoles.isDisjoint(with: Self.localToolRoles)
        let requestedBinding = LocalSavedBinding(baseURL: origin, apiPrefix: prefix,
                                                 modelID: model, contextWindow: window,
                                                 roles: requestedRoles)
        let priorStateKnown = !localProviderStateUnknown
        let priorBinding = savedLocalBinding
        localProviderSaving = true
        localProviderStatus = needsTools
            ? "Testing tool calling… this can take up to a minute."
            : "Checking the local inference app…"
        Task {
            await PendingConfigWrites.shared.begin()
            var didSendRequest = false
            do {
                guard let url = URLComponents(string: origin), url.scheme == "http",
                      url.host == "127.0.0.1", let port = url.port,
                      (1024...65535).contains(port), port != 8000, port != 8765, port != 8791,
                      url.user == nil, url.password == nil,
                      url.path.isEmpty || url.path == "/",
                      url.query == nil, url.fragment == nil,
                      !model.isEmpty, !requestedRoles.isEmpty else {
                    throw CloudSettingsError.message(
                        "Use an app on a distinct 127.0.0.1 port, select its exact model, and choose what to use it for.")
                }
                didSendRequest = true
                let object = try await request("POST", path: "inference/local-provider", body: [
                    "base_url": origin, "api_prefix": prefix, "model_id": model,
                    "context_window": window, "roles": requestedRoles.sorted(),
                ], timeout: needsTools ? 420 : 40)
                guard matchesLocalProviderState(object, baseURL: origin, apiPrefix: prefix,
                                                modelID: model, contextWindow: window,
                                                roles: requestedRoles) else {
                    throw SettingsResponseError.invalid
                }
                applyLocalProviderState(object)
                localProviderStatus = needsTools
                    ? "Tools verified at \(localProviderQualifiedContext.formatted()) tokens"
                    : "Streaming reply verified"
                self.roles = (await client.models()).roles
                await refreshCloud()
            } catch {
                let failure = error.localizedDescription
                if !didSendRequest {
                    localProviderStatus = failure
                } else if await refreshLocalProvider() {
                    self.roles = (await client.models()).roles
                    await refreshCloud()
                    var httpStatus: Int?
                    if let settingsError = error as? CloudSettingsError,
                       case let .http(statusCode, _) = settingsError {
                        httpStatus = statusCode
                    }
                    // Local probe 4xx errors occur before persistence. A 5xx
                    // can follow the save, and a lost/malformed reply leaves
                    // the commit outcome uncertain until this validated GET.
                    switch SettingsResponseValidator.localSaveRecovery(
                        priorStateKnown: priorStateKnown, prior: priorBinding,
                        refreshed: savedLocalBinding, requested: requestedBinding, httpStatus: httpStatus) {
                    case .recoveredReply:
                        localProviderStatus = "Connection saved; Harbor recovered after losing the reply."
                    case .currentTestFailed:
                        localProviderStatus = "The current local provider test failed: \(failure) "
                            + (localProviderSavedAssigned
                               ? "The earlier saved assignment remains."
                               : "Nothing is assigned to this app.")
                    case .outcomeUnknown:
                        localProviderStatus = "Harbor could not confirm whether the current local provider test completed. "
                            + (localProviderSavedAssigned
                               ? "The saved assignment remains."
                               : "No assignment is confirmed.")
                    case .savedMatchUnconfirmed:
                        localProviderStatus = "The saved assignment matches this request, but Harbor could not confirm this test completed."
                    case .failed:
                        localProviderStatus = failure
                    }
                } else {
                    localProviderStateUnknown = true
                    localProviderStatus = "Harbor could not confirm whether the change was saved. Reopen Settings to refresh before retrying."
                }
            }
            localProviderSaving = false
            await PendingConfigWrites.shared.end()
        }
    }

    /// Run the backend's tool-calling qualification without saving anything. Takes up to a
    /// minute on a large model; uses only synthetic prompts.
    func testLocalProviderTools() {
        let origin = CloudCredentialStore.normalizedBaseURL(localProviderBaseURL)
        let model = localProviderModelID.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !model.isEmpty else {
            localProviderStatus = "Choose the app's exact model first."
            return
        }
        localProviderTesting = true
        localProviderQualification = nil
        localProviderStatus = "Testing tool calling… this can take up to a minute."
        let window = localProviderContextWindow
        let prefix = localProviderAPIPrefix
        Task {
            do {
                let object = try await request("POST", path: "inference/local-provider/qualify", body: [
                    "base_url": origin, "api_prefix": prefix, "model_id": model,
                    "context_window": window,
                ], timeout: 420)  // a cold model load plus a full-window prompt can take a while
                guard SettingsResponseValidator.validQualificationResponse(object, requestedContext: window) else {
                    throw SettingsResponseError.invalid
                }
                let rows = (object["checks"] as? [[String: Any]] ?? []).compactMap { row -> LocalQualificationCheck? in
                    guard let id = row["id"] as? String, let label = row["label"] as? String,
                          let ok = row["ok"] as? Bool else { return nil }
                    return LocalQualificationCheck(id: id, label: label, ok: ok,
                                                   detail: row["detail"] as? String ?? "",
                                                   required: row["required"] as? Bool ?? true)
                }
                let qualified = SettingsResponseValidator.qualificationSucceeded(object)
                let effective = SettingsResponseValidator.contextValue(object["effective_context"]) ?? 0
                localProviderQualification = LocalQualification(
                    qualified: qualified, effectiveContext: effective,
                    hint: object["hint"] as? String ?? "", checks: rows)
                localProviderStatus = qualified
                    ? "This app can run Harbor's tools (\(effective.formatted())-token window)."
                    : "This app can't run Harbor's tools yet."
            } catch {
                localProviderStatus = error.localizedDescription
            }
            localProviderTesting = false
        }
    }

    func disconnectLocalProvider() {
        localProviderSaving = true
        localProviderStatus = "Returning everything to Harbor’s managed model…"
        localProviderQualification = nil
        Task {
            await PendingConfigWrites.shared.begin()
            do {
                let object = try await request("DELETE", path: "inference/local-provider")
                applyLocalProviderState(object)
                localProviderStatus = localProviderConnected
                    ? "The local app is still connected" : "Not connected"
                self.roles = (await client.models()).roles
            } catch {
                let failure = error.localizedDescription
                if await refreshLocalProvider() {
                    self.roles = (await client.models()).roles
                    await refreshCloud()
                    localProviderStatus = localProviderConnected ? failure : "Not connected"
                } else {
                    localProviderStateUnknown = true
                    localProviderStatus = "Harbor could not confirm whether the app was disconnected. Reopen Settings to refresh."
                }
            }
            localProviderSaving = false
            await PendingConfigWrites.shared.end()
        }
    }

    private var selectedPreset: CloudProviderPreset {
        cloudPresets.first(where: { $0.id == cloudPreset }) ?? cloudPresets[0]
    }

    func selectCloudPreset(_ id: String, fillDefaultModel: Bool = false) {
        cloudPreset = id
        guard let preset = cloudPresets.first(where: { $0.id == id }) else { return }
        cloudBaseURL = preset.baseURL
        cloudAPIPrefix = preset.apiPrefix
        if fillDefaultModel && (cloudModelID.isEmpty || cloudPresets.contains(where: { $0.defaultModelID == cloudModelID })) {
            cloudModelID = preset.defaultModelID
        }
    }

    func setCloudRole(_ role: String, enabled: Bool) {
        var next = cloudRoles
        // "Everything" (only ever from config now) runs all of Harbor on the
        // cloud model, so it stands alone.
        if enabled && role == "everything" { next = [] }
        if enabled && role != "everything" { next.remove("everything") }
        if enabled { next.insert(role) } else { next.remove(role) }
        cloudRoles = next
    }

    private func request(_ method: String, path: String,
                         body: [String: Any]? = nil,
                         timeout: TimeInterval = 40) async throws -> [String: Any] {
        // A write to a provider or its roles, even one that failed or timed out,
        // may have changed which model answers: setup's test no longer applies.
        defer {
            if method != "GET", path.hasPrefix("inference/"), !path.hasSuffix("/probe") {
                NotificationCenter.default.post(name: .harborInferenceConfigurationChanged, object: nil)
            }
        }
        var request = URLRequest(url: HarborClient.baseURL.appendingPathComponent(path))
        request.httpMethod = method
        request.timeoutInterval = timeout
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body { request.httpBody = try JSONSerialization.data(withJSONObject: body) }
        let (data, response) = try await URLSession.shared.data(for: request)
        let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        guard let http = response as? HTTPURLResponse else {
            throw SettingsResponseError.invalid
        }
        guard (200..<300).contains(http.statusCode) else {
            throw CloudSettingsError.http(statusCode: http.statusCode,
                                          detail: object?["detail"] as? String
                                          ?? "Harbor could not connect to this provider.")
        }
        guard let object, !object.isEmpty,
              SettingsResponseValidator.valid(object, path: path) else {
            throw SettingsResponseError.invalid
        }
        return object
    }

    private func matchesCloudState(_ object: [String: Any], provider: String,
                                   baseURL: String, apiPrefix: String, modelID: String,
                                   contextWindow: Int, roles: Set<String>,
                                   superModelEnabled: Bool,
                                   credentialName: String) -> Bool {
        object["enabled"] as? Bool == true
            && object["provider"] as? String == provider
            && CloudCredentialStore.normalizedBaseURL(object["base_url"] as? String ?? "") == baseURL
            && object["api_prefix"] as? String == apiPrefix
            && object["model_id"] as? String == modelID
            && object["context_window"] as? Int == contextWindow
            && Set(object["roles"] as? [String] ?? []) == roles
            && object["super_model_enabled"] as? Bool == superModelEnabled
            && object["credential_name"] as? String == credentialName
    }

    private func cloudCredentialIsReferenced(_ object: [String: Any],
                                             name: String, baseURL: String) -> Bool {
        object["enabled"] as? Bool == true
            && object["credential_name"] as? String == name
            && CloudCredentialStore.normalizedBaseURL(object["base_url"] as? String ?? "") == baseURL
    }

    private func reconcilePendingCredential(with object: [String: Any]) -> String? {
        guard let pending = PendingCloudCredential.load() else { return nil }
        let requestedStateCommitted = pending.mode == "connect"
            && matchesCloudState(object, provider: pending.provider,
                                 baseURL: pending.baseURL, apiPrefix: pending.apiPrefix,
                                 modelID: pending.modelID,
                                 contextWindow: pending.contextWindow,
                                 roles: Set(pending.roles),
                                 superModelEnabled: pending.superModelEnabled,
                                 credentialName: pending.name)
        let credentialIsReferenced = cloudCredentialIsReferenced(
            object, name: pending.name, baseURL: pending.baseURL)
        do {
            if pending.mode == "disconnect" && credentialIsReferenced {
                PendingCloudCredential.clear()
                return "The disconnect did not complete; cloud inference remains active."
            }
            if credentialIsReferenced {
                if !pending.previousName.isEmpty && !pending.previousBaseURL.isEmpty
                    && (pending.previousName != pending.name
                        || pending.previousBaseURL != pending.baseURL) {
                    try CloudCredentialStore.remove(name: pending.previousName,
                                                    baseURL: pending.previousBaseURL)
                }
            } else if pending.staged || pending.mode == "disconnect" {
                try CloudCredentialStore.remove(name: pending.name, baseURL: pending.baseURL)
            }
            PendingCloudCredential.clear()
            return requestedStateCommitted || pending.mode == "disconnect"
                ? nil
                : "The prior cloud configuration remains active."
        } catch {
            if pending.mode == "disconnect" {
                return "The retired cloud key still needs cleanup."
            }
            return credentialIsReferenced
                ? "The previous Keychain key still needs cleanup."
                : "A staged Keychain key still needs cleanup."
        }
    }

    func refreshCloud() async {
        guard let object = try? await request("GET", path: "inference/cloud") else {
            setIfChanged(\.cloudStateUnknown, true)
            setIfChanged(\.cloudStatus, "Harbor could not confirm cloud settings. Use Refresh models to retry.")
            return
        }
        // Built in locals and published once at the end, each only when it changed
        // (setIfChanged): the status used to be written up to four times per read.
        var stateUnknown = false
        let connected = object["enabled"] as? Bool ?? false
        let baseURL = object["base_url"] as? String ?? cloudBaseURL
        var apiPrefix = object["api_prefix"] as? String ?? cloudAPIPrefix
        let modelID = object["model_id"] as? String ?? cloudModelID
        let contextWindow = object["context_window"] as? Int ?? cloudContextWindow
        let roles = Set(object["roles"] as? [String] ?? [])
        let superModel = object["super_model_enabled"] as? Bool ?? false
        savedCloudBaseURL = connected ? baseURL : ""
        savedCloudCredentialName = object["credential_name"] as? String ?? "cloud"
        let provider = object["provider"] as? String ?? "openrouter"
        let preset: String
        if provider == "openrouter" {
            preset = "openrouter"
        } else if provider == "gemini" {
            preset = "gemini"
        } else if baseURL == "https://api.openai.com" {
            preset = "openai"
        } else if baseURL == "https://api.anthropic.com" {
            preset = "anthropic"
        } else if baseURL == "https://generativelanguage.googleapis.com" {
            // Saved by an earlier build as OpenAI-compatible: the next save uses the
            // Gemini API provider, which the service pins to this exact prefix.
            preset = "gemini"
            apiPrefix = "/v1beta/openai"
        } else {
            preset = "custom"
        }
        var status = connected
            ? "Connected to \(object["provider_label"] as? String ?? "cloud provider")"
            : "Local models only"
        if connected && cloudTestOutcomeUnknown {
            status = "Provider configuration is present; the last connection test outcome remains unconfirmed. Test & Save again."
        }
        let routerStatus = object["super_model_router"] as? String ?? "not_loaded"
        if superModel {
            if routerStatus == "unavailable" {
                status += ". Super Model's privacy check is unavailable on this Mac, so Super Model requests stay local"
            } else if routerStatus != "ready" {
                status += ". Super Model's privacy check is getting ready; requests stay local until it is"
            }
        }
        if let warning = reconcilePendingCredential(with: object) {
            status += ". \(warning)"
        }
        if PendingCloudCredential.load() != nil {
            stateUnknown = true
            status += ". Keychain cleanup is pending; cloud changes are paused until Refresh models succeeds"
        }
        setIfChanged(\.cloudStateUnknown, stateUnknown)
        setIfChanged(\.cloudConnected, connected)
        setIfChanged(\.cloudBaseURL, baseURL)
        setIfChanged(\.cloudAPIPrefix, apiPrefix)
        setIfChanged(\.cloudModelID, modelID)
        setIfChanged(\.cloudContextWindow, contextWindow)
        setIfChanged(\.savedCloudRoles, roles)
        setIfChanged(\.cloudRoles, roles)
        setIfChanged(\.superModelEnabled, superModel)
        setIfChanged(\.superModelRouterStatus, routerStatus)
        setIfChanged(\.cloudPreset, preset)
        setIfChanged(\.cloudStatus, status)
    }

    func connectCloud() {
        guard !cloudStateUnknown, PendingCloudCredential.load() == nil else {
            cloudStatus = "Cloud settings or Keychain cleanup are not confirmed. Refresh models before changing them."
            return
        }
        let requestedBase = CloudCredentialStore.normalizedBaseURL(cloudBaseURL)
        let requestedPrefix = cloudAPIPrefix
        let requestedModel = cloudModelID.trimmingCharacters(in: .whitespacesAndNewlines)
        let requestedRoles = Array(cloudRoles).sorted()
        // Only "everything" runs on the cloud model's own window (up to 1,048,576). The
        // service refuses more than 262,144 for single roles, and an all-cloud window read
        // before a disconnect can still be in the field.
        let requestedContext = requestedRoles.contains("everything")
            ? cloudContextWindow : min(cloudContextWindow, 262_144)
        cloudContextWindow = requestedContext
        let requestedSuperModel = superModelEnabled
        let requestedKey = cloudAPIKey
        let requestedPreset = selectedPreset
        let previousBase = savedCloudBaseURL
        let previousCredentialName = savedCloudCredentialName
        let requestedCredentialName = requestedKey.isEmpty
            ? previousCredentialName
            : "cloud-" + UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        let pendingConnect = PendingCloudCredential(
            mode: "connect", staged: !requestedKey.isEmpty,
            name: requestedCredentialName, baseURL: requestedBase,
            previousName: previousCredentialName, previousBaseURL: previousBase,
            provider: requestedPreset.provider, apiPrefix: requestedPrefix,
            modelID: requestedModel, contextWindow: requestedContext,
            roles: requestedRoles, superModelEnabled: requestedSuperModel)
        cloudSaving = true
        cloudStatus = "Testing secure connection…"
        Task {
            await PendingConfigWrites.shared.begin()
            var stagedCredential = false
            do {
                guard let url = URLComponents(string: requestedBase), url.scheme == "https",
                      url.host != nil, url.user == nil, url.password == nil,
                      url.query == nil, url.fragment == nil,
                      url.path.isEmpty || url.path == "/",
                      !requestedModel.isEmpty else {
                    throw CloudSettingsError.message(
                        "Enter an HTTPS provider origin without a path, query, credentials, or fragment, plus an exact model ID.")
                }
                if requestedKey.isEmpty && (!cloudConnected || requestedBase != previousBase
                                             || previousCredentialName.isEmpty) {
                    throw CloudSettingsError.message("Enter the provider API key for the first connection.")
                }
                if !requestedKey.isEmpty {
                    try CloudCredentialStore.save(requestedKey, name: requestedCredentialName,
                                                  baseURL: requestedBase)
                    stagedCredential = true
                }
                let body: [String: Any] = [
                    "provider": requestedPreset.provider, "base_url": requestedBase,
                    "api_prefix": requestedPrefix, "model_id": requestedModel,
                    "context_window": requestedContext, "roles": requestedRoles,
                    "super_model_enabled": requestedSuperModel,
                    "credential_name": requestedCredentialName,
                ]
                var object: [String: Any]?
                var requestError: Error?
                var recoveredStatus: String?
                var recoveredTestOutcomeUnknown = false
                do {
                    // Connect may wait up to 10 s for another Keychain read, 60 s for the
                    // person to answer macOS's key question (twice if they chose Allow
                    // rather than Always Allow), then two 30 s model tests. Giving up
                    // sooner would delete a key the service is about to save.
                    object = try await request("POST", path: "inference/cloud", body: body,
                                               timeout: 200)
                    if let response = object,
                       !matchesCloudState(response, provider: requestedPreset.provider,
                                          baseURL: requestedBase, apiPrefix: requestedPrefix,
                                          modelID: requestedModel, contextWindow: requestedContext,
                                          roles: Set(requestedRoles),
                                          superModelEnabled: requestedSuperModel,
                                          credentialName: requestedCredentialName) {
                        throw SettingsResponseError.invalid
                    }
                } catch {
                    requestError = error
                    object = nil
                    // Even an HTTP 400/500 can follow a successful save: the
                    // backend persists before warming the router and replying.
                    // Only a complete GET can establish whether the staged
                    // credential is still referenced.
                    if let current = try? await request("GET", path: "inference/cloud") {
                        if matchesCloudState(current, provider: requestedPreset.provider,
                                             baseURL: requestedBase, apiPrefix: requestedPrefix,
                                             modelID: requestedModel, contextWindow: requestedContext,
                                             roles: Set(requestedRoles),
                                             superModelEnabled: requestedSuperModel,
                                             credentialName: requestedCredentialName) {
                            object = current
                            recoveredTestOutcomeUnknown = !(error is CloudSettingsError)
                            recoveredStatus = recoveredTestOutcomeUnknown
                                ? "The requested provider configuration is present, but this connection test's outcome could not be confirmed. Test & Save again."
                                : "The provider test failed: \(error.localizedDescription). The saved configuration is still present."
                        } else {
                            if cloudCredentialIsReferenced(current,
                                                           name: requestedCredentialName,
                                                           baseURL: requestedBase) {
                                pendingConnect.save()
                                cloudStateUnknown = true
                                throw CloudSettingsError.message(
                                    "Harbor saved a different provider configuration that still uses the staged key. The key was preserved; refresh Settings before retrying.")
                            }
                            if stagedCredential {
                                do {
                                    try CloudCredentialStore.remove(name: requestedCredentialName,
                                                                    baseURL: requestedBase)
                                } catch {
                                    pendingConnect.save()
                                    cloudStateUnknown = true
                                    throw CloudSettingsError.message(
                                        "The provider change failed. The staged Keychain key will be cleaned up on the next Settings refresh.")
                                }
                            }
                            throw requestError ?? CloudSettingsError.message(
                                "The provider change was not saved.")
                        }
                    }
                }
                guard let object else {
                    pendingConnect.save()
                    cloudStateUnknown = true
                    cloudStatus = "Harbor could not confirm whether the provider change was saved. Existing access and the staged key were preserved; reopen Settings to reconcile."
                    cloudSaving = false
                    await PendingConfigWrites.shared.end()
                    return
                }
                cloudAPIKey = ""
                cloudConnected = true
                cloudTestOutcomeUnknown = recoveredTestOutcomeUnknown
                savedCloudRoles = Set(object["roles"] as? [String] ?? [])
                cloudRoles = savedCloudRoles
                cloudStateUnknown = false
                savedCloudBaseURL = requestedBase
                savedCloudCredentialName = requestedCredentialName
                cloudStatus = recoveredStatus
                    ?? "Connected to \(object["provider_label"] as? String ?? requestedPreset.label)"
                if object["restart_required"] as? Bool == true {
                    cloudStatus += ". Restarting Harbor's engine on the cloud model…"
                    NotificationCenter.default.post(name: .harborRestartBackend, object: nil)
                }
                if let router = object["super_model_router"] as? String {
                    superModelRouterStatus = router
                }
                if requestedSuperModel, object["super_model_router"] as? String != "ready" {
                    cloudStatus += ". Super Model's privacy check is getting ready; requests stay local until it is"
                }
                if !previousBase.isEmpty
                    && (previousBase != requestedBase || previousCredentialName != requestedCredentialName) {
                    do {
                        try CloudCredentialStore.remove(name: previousCredentialName,
                                                        baseURL: previousBase)
                    } catch {
                        pendingConnect.save()
                        cloudStateUnknown = true
                        cloudStatus += ". The previous Keychain key could not be removed."
                    }
                }
                self.roles = (await client.models()).roles
                await refreshLocalProvider()
                await refreshGeminiEverything()
            } catch {
                cloudStatus = error.localizedDescription
                if PendingCloudCredential.load() != nil { cloudStateUnknown = true }
            }
            cloudSaving = false
            await PendingConfigWrites.shared.end()
        }
    }

    /// Switches cloud kinds ("super_model" or a cloud role) off in the saved settings and
    /// changes nothing else. The service's own saved values are sent back with those kinds
    /// removed, never what is typed on Settings › Models, so the service stores them without
    /// testing the provider (service/main.py _only_switches_cloud_kinds_off): an outage, a
    /// rate limit or a half-typed key cannot keep a kind on. The request says it is only a
    /// switch-off, and the service refuses it if the saved settings changed meanwhile.
    /// `baseURL` is the provider the person was asked about (nil: whichever is saved).
    /// True once nothing of those kinds goes to that provider: the saved settings show them
    /// off, or the cloud was disconnected or pointed elsewhere in the meantime.
    /// Quick 1-field Smart Hybrid setup: selects the provider preset (OpenRouter,
    /// Gemini, OpenAI, or Anthropic), fills a sensible default model ID when none is
    /// typed, stores the API key in Keychain via `PlatformCredentialStore`, and enables
    /// Smart Hybrid (`super_model_enabled: true`) while keeping all personal roles local.
    func connectSmartHybrid(presetID: String, apiKey: String, modelID: String = "") {
        selectCloudPreset(presetID)
        let chosenPreset = selectedPreset
        let trimmedModel = modelID.trimmingCharacters(in: .whitespacesAndNewlines)
        cloudModelID = trimmedModel.isEmpty ? chosenPreset.defaultModelID : trimmedModel
        let trimmedKey = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedKey.isEmpty {
            cloudAPIKey = trimmedKey
        }
        cloudRoles = []
        superModelEnabled = true
        let key = CloudConsent.providerKey(preset: cloudPreset, baseURL: cloudBaseURL)
        CloudConsent.record([CloudConsent.superModel], provider: key)
        connectCloud()
    }

    /// Return from Smart Hybrid to 100% Local (Default) without losing the saved key
    /// if the user only wants to turn off Smart Hybrid. Returns `true` once confirmed off.
    func disableSmartHybridKeepLocal() async -> Bool {
        await switchOffCloudKinds([CloudConsent.superModel])
    }

    /// Fire-and-forget wrapper kept for synchronous UI button actions.
    func disableSmartHybridKeepLocal() {
        Task { @MainActor in
            _ = await switchOffCloudKinds([CloudConsent.superModel])
        }
    }

    func switchOffCloudKinds(_ kinds: [String], baseURL: String? = nil) async -> Bool {
        guard !cloudSaving, PendingCloudCredential.load() == nil,
              let saved = try? await request("GET", path: "inference/cloud") else { return false }
        guard saved["enabled"] as? Bool == true, let savedBase = saved["base_url"] as? String else { return true }
        if let baseURL, CloudCredentialStore.normalizedBaseURL(savedBase)
            != CloudCredentialStore.normalizedBaseURL(baseURL) { return true }
        guard let provider = saved["provider"] as? String,
              let prefix = saved["api_prefix"] as? String,
              let model = saved["model_id"] as? String,
              let window = saved["context_window"] as? Int,
              let credential = saved["credential_name"] as? String,
              let roles = saved["roles"] as? [String], !roles.contains("everything") else { return false }
        let off = Set(kinds)
        let superOn = saved["super_model_enabled"] as? Bool ?? false
        let keptRoles = roles.filter { !off.contains($0) }
        let keepSuper = superOn && !off.contains("super_model")
        if keptRoles.count != roles.count || keepSuper != superOn {
            // A save may have started on Settings › Models while the GET was in flight.
            guard !cloudSaving else { return false }
            cloudSaving = true
            await PendingConfigWrites.shared.begin()
            let body: [String: Any] = [
                "provider": provider, "base_url": savedBase, "api_prefix": prefix, "model_id": model,
                "context_window": window, "roles": keptRoles, "super_model_enabled": keepSuper,
                "credential_name": credential, "only_off": true,
            ]
            _ = try? await request("POST", path: "inference/cloud", body: body)
            await PendingConfigWrites.shared.end()
            cloudSaving = false
        }
        // Whatever the POST answered, only the saved settings say whether they are off.
        await refreshCloud()
        return !cloudStateUnknown && savedCloudRoles.isDisjoint(with: off)
            && !(off.contains("super_model") && superModelEnabled)
    }

    func disconnectCloud() {
        guard !cloudStateUnknown, PendingCloudCredential.load() == nil else {
            cloudStatus = "Cloud settings or Keychain cleanup are not confirmed. Refresh models before changing them."
            return
        }
        let oldBase = savedCloudBaseURL
        let oldCredentialName = savedCloudCredentialName
        let pendingDisconnect = PendingCloudCredential(
            mode: "disconnect", staged: false,
            name: oldCredentialName, baseURL: oldBase,
            previousName: "", previousBaseURL: "",
            provider: selectedPreset.provider, apiPrefix: cloudAPIPrefix,
            modelID: cloudModelID, contextWindow: cloudContextWindow,
            roles: Array(cloudRoles).sorted(),
            superModelEnabled: superModelEnabled)
        cloudSaving = true
        cloudStatus = "Returning cloud roles to local models…"
        Task {
            await PendingConfigWrites.shared.begin()
            do {
                var confirmedDisabled = false
                do {
                    let object = try await request("DELETE", path: "inference/cloud")
                    confirmedDisabled = object["enabled"] as? Bool == false
                    if object["restart_required"] as? Bool == true {
                        NotificationCenter.default.post(name: .harborRestartBackend, object: nil)
                    }
                } catch {
                    if let current = try? await request("GET", path: "inference/cloud") {
                        if current["enabled"] as? Bool == false {
                            confirmedDisabled = true
                        } else {
                            throw error
                        }
                    } else {
                        pendingDisconnect.save()
                        cloudStateUnknown = true
                        throw CloudSettingsError.message(
                            "Harbor could not confirm whether cloud inference was disabled. The existing key was preserved for reconciliation on the next Settings refresh.")
                    }
                }
                guard confirmedDisabled else {
                    throw CloudSettingsError.message("Harbor could not confirm that cloud inference was disabled.")
                }
                cloudConnected = false
                savedCloudBaseURL = ""
                savedCloudCredentialName = "cloud"
                cloudRoles = []
                savedCloudRoles = []
                cloudStateUnknown = false
                superModelEnabled = false
                cloudAPIKey = ""
                cloudStatus = "Local models only"
                if !oldBase.isEmpty {
                    do {
                        try CloudCredentialStore.remove(name: oldCredentialName, baseURL: oldBase)
                    } catch {
                        pendingDisconnect.save()
                        cloudStateUnknown = true
                        cloudStatus = "Local models only. The old cloud key could not be removed from Keychain."
                    }
                }
                self.roles = (await client.models()).roles
                await refreshLocalProvider()
                await refreshGeminiEverything()
            } catch {
                cloudStatus = error.localizedDescription
                if PendingCloudCredential.load() != nil { cloudStateUnknown = true }
            }
            cloudSaving = false
            await PendingConfigWrites.shared.end()
        }
    }

    func refreshGeminiEverything() async {
        guard !geminiEverythingBusy,
              let object = try? await request("GET", path: "inference/cloud/everything") else { return }
        setIfChanged(\.geminiEverythingAvailable, object["available"] as? Bool == true)
        setIfChanged(\.geminiEverythingEnabled, object["enabled"] as? Bool == true)
        setIfChanged(\.geminiCloudRolesOn, object["cloud_roles_on"] as? Bool == true)
        setIfChanged(\.geminiEverythingKnown, true)
    }

    /// Saves the switch, then restarts Harbor's service so every part of Harbor moves to
    /// (or back from) the cloud model together. Turning it on reads and tests the
    /// Gemini key first, so it can wait on macOS's Keychain question.
    func setGeminiEverything(_ on: Bool) async {
        guard !geminiEverythingBusy else { return }
        geminiEverythingBusy = true
        geminiEverythingProblem = nil
        defer { geminiEverythingBusy = false }
        do {
            let object = try await request("POST", path: "inference/cloud/everything",
                                           body: ["enabled": on], timeout: 200)
            geminiEverythingAvailable = object["available"] as? Bool == true
            geminiEverythingEnabled = object["enabled"] as? Bool == true
            geminiCloudRolesOn = object["cloud_roles_on"] as? Bool == true
            geminiEverythingKnown = true
            if object["restart_required"] as? Bool == true {
                NotificationCenter.default.post(name: .harborRestartBackend, object: nil)
            }
        } catch {
            geminiEverythingProblem = (error as? CloudSettingsError)?.localizedDescription
                ?? "Harbor couldn't change this setting. Try again."
            if let object = try? await request("GET", path: "inference/cloud/everything") {
                geminiEverythingAvailable = object["available"] as? Bool == true
                geminiEverythingEnabled = object["enabled"] as? Bool == true
                geminiEverythingKnown = true
            }
        }
    }

    func refreshUseLog() async {
        guard let state = await client.useLogState() else { return }
        setIfChanged(\.useLogEnabled, state["enabled"] as? Bool ?? true)
        setIfChanged(\.useLogBytes, state["bytes"] as? Int ?? 0)
        setIfChanged(\.useLogGooglePaused, state["google_paused"] as? Bool ?? false)
    }

    func setUseLogEnabled(_ on: Bool) {
        let previous = useLogEnabled
        useLogStatus = nil
        useLogEnabled = on
        Task {
            if let state = await client.setUseLogEnabled(on) {
                self.useLogEnabled = state["enabled"] as? Bool ?? on
                self.useLogBytes = state["bytes"] as? Int ?? self.useLogBytes
                self.useLogGooglePaused = state["google_paused"] as? Bool ?? self.useLogGooglePaused
            } else if let state = await client.useLogState() {
                // The write didn't land: show what the service really has.
                self.useLogEnabled = state["enabled"] as? Bool ?? true
                self.useLogBytes = state["bytes"] as? Int ?? 0
                self.useLogGooglePaused = state["google_paused"] as? Bool ?? false
            } else {
                // Nothing saved and nothing answers: the switch goes back, and says why.
                self.useLogEnabled = previous
                self.useLogStatus = "Couldn't change this. Harbor isn't answering, so the switch is back where it was."
            }
        }
    }

    func deleteUseLog() {
        useLogStatus = "Deleting…"
        Task {
            guard let result = await client.deleteUseLog() else {
                self.useLogStatus = "Couldn't delete the recorded history. Try again."
                return
            }
            self.useLogBytes = result["bytes"] as? Int ?? 0
            let freed = result["deleted_bytes"] as? Int ?? 0
            self.useLogStatus = "Deleted recorded history (\(ByteCountFormatter.string(fromByteCount: Int64(freed), countStyle: .file)))."
        }
    }

    func refreshHumanizer() async {
        guard !humanizerPending else { return }
        let confirmed = await client.humanizerEnabled()
        guard !humanizerPending else { return }
        setIfChanged(\.humanizerEnabled, confirmed)
    }

    /// One change at a time, like Save memory; the row shows what the service read back.
    func setHumanizerEnabled(_ on: Bool) {
        guard !humanizerPending else { return }
        humanizerPending = true
        Task {
            self.humanizerEnabled = await self.client.setHumanizerEnabled(on)
            self.humanizerPending = false
        }
    }

    func refreshBehavior() async {
        guard !behaviorChanging else { return }
        behaviorRequestGeneration &+= 1
        await readBehaviorSettings(generation: behaviorRequestGeneration)
    }

    private func readBehaviorSettings(generation: UInt64) async {
        let settings = await client.behaviorSettings()
        guard generation == behaviorRequestGeneration else { return }
        guard let settings, settings["updates_settled"] as? Bool == true,
              let on = settings["enabled"] as? Bool,
              let epoch = settings["control_epoch"] as? String else {
            // Written only when changed, as setIfChanged does; spelled out here
            // because the native behaviour check compiles this function alone.
            if behaviorEnabled != nil { behaviorEnabled = nil }
            behaviorControlEpoch = nil
            let unsure = "Couldn't confirm learning settings. Harbor may still be learning. Check status or try turning it off."
            if behaviorStatus != unsure { behaviorStatus = unsure }
            return
        }
        if behaviorEnabled != on { behaviorEnabled = on }
        behaviorControlEpoch = epoch
        let remote = settings["remote_active"] as? Bool ?? false
        if behaviorRemote != remote { behaviorRemote = remote }
        let phraser = settings["phraser"] as? Bool ?? true
        if behaviorPhraser != phraser { behaviorPhraser = phraser }
        if behaviorStatus != nil { behaviorStatus = nil }
    }

    func setBehaviorEnabled(_ on: Bool) {
        guard !behaviorChanging else { return }
        behaviorRequestGeneration &+= 1
        let generation = behaviorRequestGeneration
        let controlEpoch = behaviorControlEpoch
        behaviorControlEpoch = nil
        behaviorChanging = true
        behaviorStatus = on ? "Turning learning on. Waiting for confirmation…"
                            : "Turning learning off. Waiting for confirmation…"
        Task {
            if let receipt = await client.setBehaviorEnabled(on, controlEpoch: controlEpoch),
               let actual = receipt["enabled"] as? Bool,
               let epoch = receipt["control_epoch"] as? String {
                guard generation == self.behaviorRequestGeneration else { return }
                self.behaviorEnabled = actual
                self.behaviorControlEpoch = epoch
                self.behaviorRemote = receipt["remote_active"] as? Bool ?? false
                self.behaviorPhraser = receipt["phraser"] as? Bool ?? true
                self.behaviorStatus = nil
            } else {
                // A lost response may mean the write succeeded. Only a fresh
                // authoritative read can resolve it; double failure is unknown.
                await self.readBehaviorSettings(generation: generation)
            }
            guard generation == self.behaviorRequestGeneration else { return }
            if let actual = self.behaviorEnabled, actual != on {
                self.behaviorStatus = actual
                    ? "Harbor confirmed that learning is still on. The requested change was not accepted."
                    : "Harbor confirmed that learning is still off. The requested change was not accepted."
            }
            self.behaviorChanging = false
        }
    }

    /// Deletes everything Harbor learned about the user's routines, plus the
    /// untouched reminders and holds it created on its own.
    func forgetBehaviorData() {
        behaviorForgetStatus = "Forgetting…"
        // What Harbor read for those chats goes from the debug log's memory too.
        NotificationCenter.default.post(name: .harborForgetChatDebugArchive, object: nil)
        Task {
            guard let result = await client.forgetBehaviorData() else {
                self.behaviorForgetStatus = "Couldn't forget what Harbor learned. Try again."
                return
            }
            let removed = (result["removed_items"] as? [Any])?.count ?? 0
            let kept = result["kept_items"] as? Int ?? 0
            let failed = (result["files_failed"] as? [Any])?.count ?? 0
            var text = failed > 0
                ? "Forgot most of what Harbor learned, but \(failed) file\(failed == 1 ? "" : "s") couldn't be deleted. Check the folder permissions and try again."
                : "Forgot what Harbor learned."
            if removed > 0 { text += " Removed \(removed) reminder\(removed == 1 ? "" : "s") or hold\(removed == 1 ? "" : "s") Harbor had added." }
            if kept > 0 { text += " Kept \(kept) you changed." }
            self.behaviorForgetStatus = text
        }
    }

    /// Working hours and the Brief's chosen times as the service last confirmed
    /// them, kept in memory for the app's lifetime only. Settings › Brief starts
    /// from them so its hour rows are there in the first frame instead of arriving
    /// with the section's own read (which still runs on every open).
    private(set) var lastUserHours: UserHours?

    func rememberUserHours(_ hours: UserHours) { lastUserHours = hours }

    /// Reads what Settings opens on before Settings is first opened, so even the
    /// first open draws rows from confirmed values rather than growing as they
    /// arrive. Once per launch; every open still reads them again (refreshQuick
    /// and each section's own reads). Waits a few seconds so it stays off the
    /// service's start.
    func warmUp() {
        guard !warmedUp else { return }
        warmedUp = true
        Task {
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            // General's Voice row: macOS's voice list, read off the main thread.
            ReadAloudVoice.warmForOpening()
            await self.refreshQuick()
            // Privacy's "Let Harbor act for me" row and its notes.
            await ActForMeModel.shared.refresh()
            // Brief's hour rows and Text me.
            if let hours = await self.client.userHours(), self.lastUserHours == nil { self.lastUserHours = hours }
            await NotchSettingsTextMe.warmUp()
            // Privacy's Use apps for me: also puts the native switch in step with the service.
            await NotchSettingsAppControl.warmUp()
        }
    }
    private var warmedUp = false

    /// The switches the notch's settings read as they open, without the models and providers.
    func refreshQuick() async {
        await refreshFullAccess()
        await refreshSaveWhenAway()
        await refreshSaveMemory()
        await refreshBehavior()
        await refreshBriefTimes()
    }

    func refreshSaveWhenAway() async {
        guard !saveWhenAwayPending else { return }
        let confirmed = await client.saveWhenAwayState()
        let applies = await client.saveWhenAwayApplies()
        guard !saveWhenAwayPending else { return }
        setIfChanged(\.saveWhenAway, confirmed)
        setIfChanged(\.saveWhenAwayApplies, applies)
    }

    /// One change at a time; the row shows what the service confirmed.
    func setSaveWhenAway(_ on: Bool) {
        guard !saveWhenAwayPending else { return }
        saveWhenAwayPending = true
        Task {
            var confirmed = await self.client.setSaveWhenAway(on)
            // A lost reply may mean the write happened; only a fresh read can tell.
            if confirmed == nil { confirmed = await self.client.saveWhenAwayState() }
            self.saveWhenAwayApplies = await self.client.saveWhenAwayApplies()
            self.saveWhenAway = confirmed
            self.saveWhenAwayPending = false
        }
    }

    func refreshAttachmentBackground() async {
        guard !attachmentBackgroundPending else { return }
        let confirmed = await client.attachmentBackgroundState()
        guard !attachmentBackgroundPending else { return }
        setIfChanged(\.attachmentBackground, confirmed)
    }

    /// One change at a time; the row shows what the service confirmed.
    func setAttachmentBackground(_ on: Bool) {
        guard !attachmentBackgroundPending else { return }
        attachmentBackgroundPending = true
        Task {
            var confirmed = await self.client.setAttachmentBackground(on)
            // A lost reply may mean the write happened; only a fresh read can tell.
            if confirmed == nil { confirmed = await self.client.attachmentBackgroundState() }
            self.attachmentBackground = confirmed
            self.attachmentBackgroundPending = false
        }
    }

    func refreshMailDraftedLine() async {
        guard !mailDraftedLinePending else { return }
        let confirmed = await client.mailDraftedLineState()
        guard !mailDraftedLinePending else { return }
        mailDraftedLine = confirmed
    }

    /// One change at a time; the row shows what the service confirmed.
    func setMailDraftedLine(_ on: Bool) {
        guard !mailDraftedLinePending else { return }
        mailDraftedLinePending = true
        Task {
            var confirmed = await self.client.setMailDraftedLine(on)
            // A lost reply may mean the write happened; only a fresh read can tell.
            if confirmed == nil { confirmed = await self.client.mailDraftedLineState() }
            self.mailDraftedLine = confirmed
            self.mailDraftedLinePending = false
        }
    }

    func refreshSaveMemory() async {
        guard !saveMemoryPending else { return }
        let confirmed = await client.saveMemoryState()
        let reply = await client.saveMemoryReply()
        guard !saveMemoryPending else { return }
        setIfChanged(\.saveMemory, confirmed)
        setIfChanged(\.saveMemoryDetail, reply.flatMap { SaveMemoryDetail(json: $0) })
    }

    /// One change at a time, like Save power; the row shows what the service confirmed.
    func setSaveMemory(_ on: Bool) {
        guard !saveMemoryPending else { return }
        saveMemoryPending = true
        Task {
            var confirmed = await self.client.setSaveMemory(on)
            if confirmed == nil { confirmed = await self.client.saveMemoryState() }
            self.saveMemoryDetail = await self.client.saveMemoryReply().flatMap { SaveMemoryDetail(json: $0) }
            self.saveMemory = confirmed
            self.saveMemoryPending = false
        }
    }

    func refreshFullAccess() async {
        guard !fullAccessPending else { return }
        let confirmed = await client.fullAccessState()
        guard !fullAccessPending else { return }
        setIfChanged(\.fullAccess, confirmed)
    }

    func setFullAccess(_ on: Bool) {
        guard !fullAccessPending else { return }
        fullAccessPending = true
        Task { await self.confirmFullAccess(on) }
    }

    /// Ask for Full access on or off and return what the service confirmed.
    /// One change at a time: while one is pending, another is refused (nil).
    func requestFullAccess(_ on: Bool) async -> Bool? {
        guard !fullAccessPending else { return nil }
        fullAccessPending = true
        return await confirmFullAccess(on)
    }

    @discardableResult
    private func confirmFullAccess(_ on: Bool) async -> Bool? {
        let reply = await client.requestFullAccessReporting(on)
        var confirmed = reply.confirmed
        // A lost reply may mean the write happened; only a fresh read can tell.
        if confirmed == nil { confirmed = await client.fullAccessState() }
        fullAccess = confirmed
        // A lost reply says nothing about the save, so an earlier "couldn't
        // save" stands until a reply says how this one went: the saved file is
        // still the old one until a change is saved.
        if reply.confirmed != nil || reply.problem != nil { fullAccessSaveProblem = reply.problem }
        fullAccessPending = false
        return confirmed
    }

    func refreshStandingRules() async {
        guard !standingRulesBusy else { return }
        standingRulesBusy = true
        standingRules = await SettingsLoader.standingRulesReply()
        standingRulesAsked = true
        standingRulesBusy = false
    }

    /// Removes one rule, then reads the list again: the service's "ok" only says
    /// the tool had rules, so the fresh list decides whether this one went.
    func removeStandingRule(_ rule: StandingRule) {
        guard !standingRulesBusy else { return }
        standingRulesBusy = true
        standingRulesStatus = nil
        Task {
            var removed = false
            if let url = rule.removeURL(base: HarborClient.baseURL) {
                var req = URLRequest(url: url)
                req.httpMethod = "DELETE"
                if let (data, response) = try? await URLSession.shared.data(for: req),
                   let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
                   let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                    removed = object["ok"] as? Bool == true
                }
            }
            if let now = await SettingsLoader.standingRulesReply() {
                self.standingRules = now
                if now.contains(rule) { self.standingRulesStatus = StandingRule.removeFailed }
            } else if removed {
                self.standingRules = self.standingRules?.filter { $0 != rule }
            } else {
                self.standingRulesStatus = StandingRule.removeFailed
            }
            self.standingRulesBusy = false
        }
    }

    private static func standingRulesReply() async -> [StandingRule]? {
        let url = HarborClient.baseURL.appendingPathComponent("permissions")
        guard let (data, response) = try? await URLSession.shared.data(from: url),
              let http = response as? HTTPURLResponse, http.statusCode == 200 else { return nil }
        return StandingRule.parse(data)
    }

    #if HARBOR_NOTCH_QA || HARBOR_CHAT_QA
    func qaShow(fullAccess: Bool?, briefTimes: HarborClient.BriefTimes?,
                saveWhenAway: Bool? = nil, saveMemory: Bool? = nil, humanizer: Bool? = nil) {
        self.fullAccess = fullAccess
        self.briefTimes = briefTimes
        self.saveWhenAway = saveWhenAway
        self.saveMemory = saveMemory
        self.humanizerEnabled = humanizer
    }
    #endif

    var fullAccessExplanation: String {
        if fullAccessPending { return "Updating Full access. Waiting for confirmation…" }
        guard let on = fullAccess else {
            return "Full access hasn't been confirmed. Harbor may still be acting without asking. Check status or turn it off."
        }
        let state = on ? "Commands, file changes, drafts and mailbox tidying run without asking. Sending, "
                           + "calendar and contacts changes, deleting folders, AppleScript, skills and MCP tools still ask."
                       : "Off by default — risky actions pause for your confirmation. Power users can turn this on to auto-run routine commands, file changes, drafts, and mailbox tidying without asking."
        guard let problem = fullAccessSaveProblem else { return state }
        return state + " " + problem
    }

    func refreshBriefTimes() async {
        guard !briefTimesPending else { return }
        let confirmed = await client.briefTimes()
        guard !briefTimesPending else { return }
        setIfChanged(\.briefTimes, confirmed)
    }

    func setBriefTimes(morning: Int? = nil, evening: Int? = nil) {
        guard !briefTimesPending else { return }
        briefTimesPending = true
        Task {
            var confirmed = await client.setBriefTimes(morning: morning, evening: evening)
            if confirmed == nil { confirmed = await client.briefTimes() }
            self.briefTimes = confirmed
            self.briefTimesPending = false
        }
    }

    /// What "Learn my routines" does with data, which differs when a remote
    /// inference server is configured (the learned summary is part of the prompt,
    /// and wording / event labeling would send calendar titles to that server).
    /// The notch's settings show exactly this.
    var behaviorExplanation: String {
        if behaviorChanging {
            return behaviorStatus ?? "Updating learning settings. Waiting for confirmation…"
        }
        guard let enabled = behaviorEnabled else {
            return behaviorStatus
                ?? "Learning status has not been confirmed. Harbor may still be learning. Check status or turn learning off."
        }
        let sources = "Learns from your calendar, reminders, message timing and how you use Harbor. "
            + "Optional app, website, email and message interpretation has separate source controls in Memory › Routines. "
            + "Nudges at most 4 a day. "
        guard enabled else {
            return "Off. Harbor is not learning your routines or sending nudges. What it already "
                + "learned stays on this Mac and is still deleted automatically as it ages; "
                + "use Forget to erase it now."
        }
        guard behaviorRemote else {
            return sources + "What it learns stays on this Mac, and old data is deleted automatically."
        }
        if behaviorPhraser {
            return sources + "Learned data is stored on this Mac, but you use a remote inference "
                + "server: nudge wording and event categorization send calendar titles and nudge "
                + "details to your configured server, and a short summary of your routines is part "
                + "of the prompts it receives."
        }
        return sources + "Learned data is stored on this Mac, but you use a remote inference server: "
            + "a short summary of your routines is part of the prompts it receives. Nudge wording "
            + "and event categorization are off, so calendar titles are not sent for them."
    }

    func setIdleMinutes(_ minutes: Double) {
        idleMinutes = minutes
        idleSaveProblem = nil
        idleSaveGeneration += 1
        let generation = idleSaveGeneration
        Task {
            let confirmed = await SettingsLoader.idleTimeoutReply(setting: minutes)
            if let confirmed { self.confirmedIdleMinutes = confirmed }
            // Only the latest change decides what the row shows.
            guard generation == self.idleSaveGeneration else { return }
            if let confirmed {
                self.idleMinutes = confirmed
            } else {
                self.idleMinutes = self.confirmedIdleMinutes
                self.idleSaveProblem = QuickSettingsText.idleUnloadSaveProblem
            }
        }
    }

    /// GET /idle_timeout, or POST it with `setting`. Nil when the service didn't
    /// answer with the minutes it now uses: unreachable, an error status, or no value.
    private static func idleTimeoutReply(setting minutes: Double? = nil) async -> Double? {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("idle_timeout"))
        if let minutes {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["idle_minutes": minutes])
        }
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
              let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let value = object["idle_minutes"] as? Double, value.isFinite, value >= 0 else { return nil }
        return value
    }

    func set(_ role: String, _ model: String) {
        let previous = roles[role]
        roles[role] = model
        roleSaveProblem = nil
        saving = true
        Task {
            await PendingConfigWrites.shared.begin()
            var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("config"))
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["role": role, "model": model])
            var saved = false
            if let (data, response) = try? await URLSession.shared.data(for: req),
               let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
               let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] {
                saved = object["ok"] as? Bool == true
            }
            // Not saved: the menu goes back, unless a later pick or a refresh
            // already replaced this one.
            if !saved, self.roles[role] == model {
                self.roles[role] = previous
                self.roleSaveProblem = RoleModelChoices.saveProblem
            }
            self.saving = false
            await PendingConfigWrites.shared.end()
            // A role now points at another model: setup's test no longer applies.
            NotificationCenter.default.post(name: .harborInferenceConfigurationChanged, object: nil)
        }
    }

    // MARK: Confirmed async updates (used by SettingsDefaultsResetter)

    @discardableResult
    func refreshIdleMinutes() async -> Bool {
        guard let idle = await SettingsLoader.idleTimeoutReply() else { return false }
        setIfChanged(\.idleMinutes, idle)
        confirmedIdleMinutes = idle
        return true
    }

    func setIdleMinutesAndConfirm(_ minutes: Double) async -> Bool {
        idleMinutes = minutes
        idleSaveProblem = nil
        idleSaveGeneration += 1
        let generation = idleSaveGeneration
        let confirmed = await SettingsLoader.idleTimeoutReply(setting: minutes)
        if let confirmed { self.confirmedIdleMinutes = confirmed }
        guard generation == self.idleSaveGeneration else { return false }
        if let confirmed {
            self.idleMinutes = confirmed
            return abs(confirmed - minutes) < 0.001
        } else {
            self.idleMinutes = self.confirmedIdleMinutes
            self.idleSaveProblem = QuickSettingsText.idleUnloadSaveProblem
            return false
        }
    }

    func setSaveWhenAwayAndConfirm(_ on: Bool) async -> Bool {
        guard !saveWhenAwayPending else { return false }
        saveWhenAwayPending = true
        defer { saveWhenAwayPending = false }
        var confirmed = await client.setSaveWhenAway(on)
        if confirmed == nil { confirmed = await client.saveWhenAwayState() }
        saveWhenAwayApplies = await client.saveWhenAwayApplies()
        saveWhenAway = confirmed
        return confirmed == on
    }

    func setSaveMemoryAndConfirm(_ on: Bool) async -> Bool {
        guard !saveMemoryPending else { return false }
        saveMemoryPending = true
        defer { saveMemoryPending = false }
        var confirmed = await client.setSaveMemory(on)
        if confirmed == nil { confirmed = await client.saveMemoryState() }
        saveMemoryDetail = await client.saveMemoryReply().flatMap { SaveMemoryDetail(json: $0) }
        saveMemory = confirmed
        return confirmed == on
    }

    func setHumanizerEnabledAndConfirm(_ on: Bool) async -> Bool {
        guard !humanizerPending else { return false }
        humanizerPending = true
        defer { humanizerPending = false }
        var confirmed = await client.setHumanizerEnabled(on)
        if confirmed == nil { confirmed = await client.humanizerEnabled() }
        humanizerEnabled = confirmed
        return confirmed == on
    }

    func setMailDraftedLineAndConfirm(_ on: Bool) async -> Bool {
        guard !mailDraftedLinePending else { return false }
        mailDraftedLinePending = true
        defer { mailDraftedLinePending = false }
        var confirmed = await client.setMailDraftedLine(on)
        if confirmed == nil { confirmed = await client.mailDraftedLineState() }
        mailDraftedLine = confirmed
        return confirmed == on
    }

    func setAttachmentBackgroundAndConfirm(_ on: Bool) async -> Bool {
        guard !attachmentBackgroundPending else { return false }
        attachmentBackgroundPending = true
        defer { attachmentBackgroundPending = false }
        var confirmed = await client.setAttachmentBackground(on)
        if confirmed == nil { confirmed = await client.attachmentBackgroundState() }
        attachmentBackground = confirmed
        return confirmed?.enabled == on
    }
}

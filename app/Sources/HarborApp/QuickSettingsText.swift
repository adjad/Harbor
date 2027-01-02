import Foundation

/// What `GET /memory_saver` says beyond the switch itself: whether Save memory can
/// act right now, so its row never promises memory it can't free.
struct SaveMemoryDetail: Equatable {
    var applies: Bool
    /// `not_gemma`, `pinned`, `not_reported` or `not_omlx`; nil when `applies`.
    var whyNot: String?
    /// Another app used the model on the user's oMLX in the last 30 minutes.
    var otherApp: Bool
    /// Harbor runs on the user's own oMLX app, not its built-in engine.
    var onOMLX: Bool

    init(applies: Bool, whyNot: String? = nil, otherApp: Bool = false, onOMLX: Bool = false) {
        self.applies = applies
        self.whyNot = whyNot
        self.otherApp = otherApp
        self.onOMLX = onOMLX
    }

    /// Nil when the reply doesn't say whether Save memory applies.
    init?(json data: Data) {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let applies = obj["applies"] as? NSNumber,
              CFGetTypeID(applies) == CFBooleanGetTypeID() else { return nil }
        self.init(applies: applies.boolValue,
                  whyNot: obj["why_not"] as? String,
                  otherApp: (obj["other_app"] as? NSNumber)?.boolValue ?? false,
                  onOMLX: (obj["engine"] as? String) == "omlx")
    }
}

/// What the local engine has resident, from the service's `/models/memory`.
/// `bytes` is nil when the engine measured no footprint for a model, and the
/// whole value is nil when the service can't say (a remote engine, or the read
/// failed). Never an estimate.
struct ModelMemory: Equatable {
    struct Resident: Equatable { let id: String; let bytes: Int64? }
    let models: [Resident]

    /// The sum, only when every resident model has a measured size.
    var totalBytes: Int64? {
        let sizes = models.compactMap(\.bytes)
        return sizes.count == models.count ? sizes.reduce(0, +) : nil
    }

    static func parse(_ obj: [String: Any]?) -> ModelMemory? {
        guard let obj, obj["available"] as? Bool == true, let rows = obj["models"] as? [[String: Any]] else { return nil }
        return ModelMemory(models: rows.compactMap { row in
            guard let id = row["id"] as? String, !id.isEmpty else { return nil }
            let number = row["bytes"] as? NSNumber
            let bytes = number.flatMap { CFGetTypeID($0) == CFBooleanGetTypeID() ? nil : $0.int64Value }
            return Resident(id: id, bytes: bytes.flatMap { $0 > 0 ? $0 : nil })
        })
    }
}

/// The Ask model's audio and vision encoders on Harbor's own engine, from
/// `/engine`'s `encoders`. Nil when the service can't say (the user's oMLX, an
/// older engine, no answer). On demand, each loads when a clip or picture needs
/// it and leaves memory after `idleSeconds` unused.
struct EncoderResidency: Equatable {
    struct Tower: Equatable { let name: String; let resident: Bool; let bytes: Int64? }
    let onDemand: Bool
    let idleSeconds: Double?
    let towers: [Tower]

    static func parse(_ value: Any?) -> EncoderResidency? {
        guard let obj = value as? [String: Any],
              let onDemand = obj["on_demand"] as? NSNumber, CFGetTypeID(onDemand) == CFBooleanGetTypeID(),
              let rows = obj["towers"] as? [String: Any] else { return nil }
        let idle = (obj["idle_release_s"] as? NSNumber).flatMap {
            CFGetTypeID($0) == CFBooleanGetTypeID() || $0.doubleValue <= 0 ? nil : $0.doubleValue }
        let towers = ["audio", "vision"].compactMap { name -> Tower? in
            guard let row = rows[name] as? [String: Any], let state = row["state"] as? String else { return nil }
            let number = row["bytes"] as? NSNumber
            let bytes = number.flatMap { CFGetTypeID($0) == CFBooleanGetTypeID() || $0.int64Value <= 0 ? nil : $0.int64Value }
            return Tower(name: name, resident: state == "resident" || state == "loading", bytes: bytes)
        }
        return EncoderResidency(onDemand: onDemand.boolValue, idleSeconds: idle, towers: towers)
    }
}

/// Quick settings shows one section at a time. Five single-row tabs group every
/// setting by mental model: General, Schedule, Models, Accounts, and Privacy.
/// Rare knobs and technical plumbing sit behind clean sub-pages or disclosures,
/// and instant search jumps straight to any setting.
enum QuickSettingsSection: String, CaseIterable, Identifiable {
    case general, schedule, models, accounts, privacy

    var id: String { rawValue }

    var title: String {
        switch self {
        case .general: return "General"
        case .schedule: return "Schedule"
        case .models: return "Models"
        case .accounts: return "Accounts"
        case .privacy: return "Privacy"
        }
    }

    /// What's inside, for the button's tooltip and VoiceOver.
    var contents: String {
        switch self {
        case .general: return "Open at login, Text size, Ask shortcut, Ambient shortcuts, Read answers aloud, Voice, Speaking rate, Extra tabs, Reply & drafting options, and About Harbor"
        case .schedule: return "Daily summary, Brief refresh schedule, your working and quiet hours, calendar sync, and Text me alerts"
        case .models: return "Local only, Smart Hybrid, and Full Cloud modes, General use and Coding models, Save power, Save memory, local apps, cloud routing, Setup guide, and Engine & tuning (model folders, GPU power limits, sampling, idle unloading)"
        case .accounts: return "Google accounts, " + (BuildFeatures.whatsApp ? "WhatsApp, Slack and Discord" : "Slack and Discord")
            + ", People can ask Harbor, and iPhone companion pairing"
        case .privacy: return "Full access, Act for me, standing rules, Mac permissions, what Harbor reads and learns, Local request log, encrypted vault, troubleshooting, and Reset settings to defaults"
        }
    }

    /// Five sections fit cleanly on one row; narrow 320 pt panels fall back to 3 + 2.
    static let firstRow: [QuickSettingsSection] = [.general, .schedule, .models]
    static let secondRow: [QuickSettingsSection] = [.accounts, .privacy]

    /// Legacy section names redirected to where their settings now live, so a saved
    /// choice or deep link from before lands on the right tab.
    static let merged: [String: QuickSettingsSection] = [
        "voice": .general,
        "brief": .schedule,
        "power": .models,
        "apps": .accounts,
        "phone": .accounts,
        "google": .accounts,
        "advanced": .privacy,
    ]

    /// The section last shown. A Text size change rebuilds the panel, and it must
    /// not throw the person back to General.
    static let defaultsKey = "harbor.quickSettings.section"

    static func saved(in defaults: UserDefaults = .standard) -> QuickSettingsSection {
        guard let raw = defaults.string(forKey: defaultsKey) else { return .general }
        return QuickSettingsSection(rawValue: raw) ?? merged[raw] ?? .general
    }

    func save(in defaults: UserDefaults = .standard) { defaults.set(rawValue, forKey: Self.defaultsKey) }
}

/// Sub-pages inside General.
enum NotchGeneralPage: String, Equatable {
    case overview, replies
}

/// Sub-pages inside Schedule.
enum NotchSchedulePage: String, Equatable {
    case overview, textMe
}

/// Sub-pages inside Accounts. Platforms from GET /platforms use `.platform(id)`.
enum NotchAccountsPage: Equatable {
    case overview
    case google
    case platform(String)
    case delegate
    case phone
    case browser
}

/// Sub-pages inside Privacy.
enum NotchPrivacyPage: String, Equatable {
    case overview, standingRules
}

/// Destination used by instant Settings search to open the exact tab and sub-page.
struct QuickSettingsRoute: Equatable {
    var section: QuickSettingsSection
    var generalPage: NotchGeneralPage = .overview
    var schedulePage: NotchSchedulePage = .overview
    var modelsPage: NotchModelsPage = .overview
    var accountsPage: NotchAccountsPage = .overview
    var privacyPage: NotchPrivacyPage = .overview
    var openTroubleshooting = false
    var openGoogleAdvanced = false
}

/// One searchable setting entry for the notch Settings search bar.
struct QuickSettingsSearchEntry: Identifiable, Equatable {
    let id: String
    let title: String
    let detail: String
    let breadcrumb: String
    let keywords: String
    let route: QuickSettingsRoute
}

enum QuickSettingsSearchIndex {
    private static var accessibilityPermissionLabel: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 3))
            ? "System & App Protection Override" : "Accessibility"
    }

    private static var diskPermissionLabel: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
            ? "Files & Folders" : "Full Disk Access"
    }

    static var all: [QuickSettingsSearchEntry] { [
        // General
        .init(id: "login", title: "Open Harbor when you log in", detail: "Launch at login",
              breadcrumb: "General", keywords: "login startup boot launch",
              route: .init(section: .general)),
        .init(id: "text-size", title: "Text size", detail: "Default, Large, Extra large",
              breadcrumb: "General", keywords: "font size zoom scale accessibility",
              route: .init(section: .general)),
        .init(id: "ask-shortcut", title: "Ask shortcut", detail: "Global hotkey to open Ask",
              breadcrumb: "General", keywords: "hotkey shortcut keybind keyboard",
              route: .init(section: .general)),
        .init(id: "ambient-shortcuts", title: "Ambient shortcuts", detail: "Instant Reply (Right ⌘ × 2), Local Summarize, Local Proofread",
              breadcrumb: "General", keywords: "ambient shortcuts instant reply summarize proofread right command hotkey local",
              route: .init(section: .general)),
        .init(id: "voice", title: "Read answers aloud & Voice", detail: "Speech mode, macOS voice picker, speaking rate",
              breadcrumb: "General", keywords: "voice speech tts audio speak rate novelty",
              route: .init(section: .general)),
        .init(id: "extra-tabs", title: "Extra tabs", detail: "Choose up to 2 tabs (Study, Meet, Ideate)",
              breadcrumb: "General", keywords: "wildcard study meet ideate sketch tabs",
              route: .init(section: .general)),
        .init(id: "replies", title: "Reply & drafting options", detail: "Human-sounding replies, AI mail line, reply details",
              breadcrumb: "General › Replies", keywords: "draft humanizer email signature debug reply details mark mail",
              route: .init(section: .general, generalPage: .replies)),
        .init(id: "about", title: "About Harbor & updates", detail: "Version, automatic updates, help, GitHub issue, terms",
              breadcrumb: "General", keywords: "version update sparkle about help github bug privacy terms licenses acknowledgements",
              route: .init(section: .general)),
        .init(id: "setup-memory", title: "Setup & Memory links", detail: "Re-open onboarding, Memory, and Research",
              breadcrumb: "Privacy › System", keywords: "setup onboarding permissions memory research about you",
              route: .init(section: .privacy, openTroubleshooting: true)),

        // Schedule
        .init(id: "daily-summary", title: "Daily summary", detail: "Morning and evening recap times",
              breadcrumb: "Schedule", keywords: "brief morning evening summary",
              route: .init(section: .schedule)),
        .init(id: "brief-updates", title: "Refresh schedule", detail: "Automatic or custom 24-hour refresh grid",
              breadcrumb: "Schedule", keywords: "brief updates hours 24h custom grid schedule",
              route: .init(section: .schedule)),
        .init(id: "working-hours", title: "Working hours & days", detail: "When Harbor plans your day",
              breadcrumb: "Schedule", keywords: "working hours days schedule mon fri",
              route: .init(section: .schedule)),
        .init(id: "quiet-hours", title: "Quiet hours", detail: "Hold notifications while you sleep",
              breadcrumb: "Schedule", keywords: "quiet sleep dnd notifications move offers",
              route: .init(section: .schedule)),
        .init(id: "calendar-sync", title: "Add Harbor's plan to your calendar", detail: "Sync planned blocks to a calendar",
              breadcrumb: "Schedule", keywords: "calendar sync eventkit day plan",
              route: .init(section: .schedule)),
        .init(id: "text-me", title: "Text me alerts", detail: "Self-texting via Messages, categories & test text",
              breadcrumb: "Schedule › Text me", keywords: "text me sms imessage messages alert reminders deadlines urgent",
              route: .init(section: .schedule, schedulePage: .textMe)),

        // Models
        .init(id: "inference-mode", title: "How Harbor answers", detail: "Local only, Smart Hybrid, or Full Cloud",
              breadcrumb: "Models", keywords: "local hybrid cloud gemini openrouter openai anthropic api key everything",
              route: .init(section: .models, modelsPage: .overview)),
        .init(id: "model-choices", title: "General use & Coding models", detail: "Pick a model for each kind of work",
              breadcrumb: "Models", keywords: "model picker general coding gemma qwen",
              route: .init(section: .models, modelsPage: .overview)),
        .init(id: "power-saver", title: "Save power & Save memory", detail: "Battery saver and idle chat memory saver",
              breadcrumb: "Models", keywords: "power battery memory saver ram",
              route: .init(section: .models, modelsPage: .overview)),
        .init(id: "local-app", title: "Local app (oMLX / Ollama)", detail: "Address, API prefix, context window, tool calling",
              breadcrumb: "Models › Local app", keywords: "omlx ollama local app endpoint prefix context window tool calling",
              route: .init(section: .models, modelsPage: .local)),
        .init(id: "cloud-routing", title: "Advanced cloud routing", detail: "Super Model, endpoint, API key & per-role routing",
              breadcrumb: "Models › Cloud", keywords: "cloud super model endpoint api key custom consent roles",
              route: .init(section: .models, modelsPage: .cloud)),
        .init(id: "engine-tuning", title: "Engine & tuning", detail: "Model folders, GPU power limits, sampling, idle unload, RAM",
              breadcrumb: "Models › Engine & tuning", keywords: "gpu power limits watts folder path sampling temperature top-p top-k idle unload memory ram",
              route: .init(section: .models, modelsPage: .advanced)),
        .init(id: "setup-guide", title: "Setup guide", detail: "Check engine, downloads, and first-run setup",
              breadcrumb: "Models › Setup guide", keywords: "setup guide onboarding engine download",
              route: .init(section: .models, modelsPage: .setup)),

        // Accounts
        .init(id: "google", title: "Google accounts", detail: "Gmail, Calendar, Tasks, Drive & Workspace tools",
              breadcrumb: "Accounts › Google", keywords: "google gmail calendar tasks drive docs oauth workspace mcp client secret",
              route: .init(section: .accounts, accountsPage: .google)),
        .init(id: "google-advanced", title: "Custom OAuth client & MCP", detail: "Workspace MCP server, Mail dedup, own client ID/secret",
              breadcrumb: "Accounts › Google", keywords: "oauth client secret id mcp dedup workspace",
              route: .init(section: .accounts, accountsPage: .google, openGoogleAdvanced: true)),
        .init(id: "apps", title: BuildFeatures.whatsApp ? "WhatsApp, Slack & Discord" : "Slack & Discord",
              detail: "Connect messaging apps and pick chats Harbor reads",
              breadcrumb: "Accounts",
              keywords: (BuildFeatures.whatsApp ? "whatsapp " : "") + "slack discord chat token full disk access messaging apps",
              route: .init(section: .accounts, accountsPage: .overview)),
        .init(id: "delegate", title: "People can ask Harbor", detail: "Slack/Discord free-time assistant bot",
              breadcrumb: "Accounts › Assistant bot", keywords: "delegate bot free time people ask meeting away channel",
              route: .init(section: .accounts, accountsPage: .delegate)),
        .init(id: "phone", title: "iPhone companion", detail: "Wi-Fi, iCloud & Tailscale status, QR pairing & paired devices",
              breadcrumb: "Accounts › iPhone", keywords: "phone iphone qr wifi wi-fi icloud tailscale gateway pair revoke mobile",
              route: .init(section: .accounts, accountsPage: .phone)),
        .init(id: "browser-extension", title: "Browser extension", detail: "Chrome & Safari pairing code and connected browsers",
              breadcrumb: "Accounts › Browser extension", keywords: "browser extension chrome safari pair code loopback web",
              route: .init(section: .accounts, accountsPage: .browser)),

        // Privacy
        .init(id: "full-access", title: "Full access", detail: "Run routine commands and file changes without asking",
              breadcrumb: "Privacy", keywords: "full access autonomous amber safety",
              route: .init(section: .privacy)),
        .init(id: "act-for-me", title: "Let Harbor act for me", detail: "Proactive actions with Undo",
              breadcrumb: "Privacy", keywords: "act for me proactive undo",
              route: .init(section: .privacy)),
        .init(id: "standing-rules", title: "Standing rules", detail: "Always allow / Always block rules",
              breadcrumb: "Privacy › Standing rules", keywords: "standing rules always allow block grants",
              route: .init(section: .privacy, privacyPage: .standingRules)),
        .init(id: "mac-permissions", title: "Mac permissions",
              detail: "Screen Recording, \(accessibilityPermissionLabel), \(diskPermissionLabel)",
              breadcrumb: "Privacy", keywords: "mac permissions screen recording accessibility system app protection override files folders fda",
              route: .init(section: .privacy)),
        .init(id: "privacy-sources", title: "What Harbor reads", detail: "Browser history, Contacts, Mail, attachments, writing style",
              breadcrumb: "Privacy", keywords: "browser history contacts mail facts shadow attachments writing style",
              route: .init(section: .privacy)),
        .init(id: "routines", title: "Learn my routines", detail: "Behavioral routine learning & forget",
              breadcrumb: "Privacy", keywords: "routines learn behavior forget memory",
              route: .init(section: .privacy)),
        .init(id: "request-log", title: "Local request log (90 days)", detail: "Private on-device log (formerly Learn from my use)",
              breadcrumb: "Privacy", keywords: "use log request log history delete 90 days learn from my use",
              route: .init(section: .privacy)),
        .init(id: "vault", title: "Encrypted vault", detail: "Encrypt local Harbor data and recovery key",
              breadcrumb: "Privacy", keywords: "vault encrypt recovery key security",
              route: .init(section: .privacy)),
        .init(id: "troubleshooting", title: "System & troubleshooting", detail: "Mail history scan, debug log, report last reply, reset settings, Reset Harbor",
              breadcrumb: "Privacy › System", keywords: "troubleshooting debug log export mail history report last reply",
              route: .init(section: .privacy, openTroubleshooting: true)),
        .init(id: "reset-defaults", title: "Reset settings to defaults", detail: "Resets toggleable preferences without deleting accounts or keys",
              breadcrumb: "Privacy › System", keywords: "reset defaults restore default settings toggles",
              route: .init(section: .privacy, openTroubleshooting: true)),
        .init(id: "reset-harbor", title: "Reset Harbor", detail: "Clear local state and return to first-time setup",
              breadcrumb: "Privacy › System", keywords: "reset harbor wipe start over",
              route: .init(section: .privacy, openTroubleshooting: true)),
    ] }

    static func search(_ query: String) -> [QuickSettingsSearchEntry] {
        let trimmed = query.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !trimmed.isEmpty else { return [] }
        let terms = trimmed.split(separator: " ").map(String.init)
        return all.filter { entry in
            let haystack = "\(entry.title) \(entry.detail) \(entry.breadcrumb) \(entry.keywords)".lowercased()
            return terms.allSatisfy { haystack.contains($0) }
        }
    }
}

/// The groups under Advanced (retained for QA fixtures and source compatibility).
enum NotchAdvancedGroup: String, CaseIterable, Identifiable {
    case models, privacy, replies, background, setup, troubleshooting

    var id: String { rawValue }

    var title: String {
        switch self {
        case .models: return "Models and memory"
        case .privacy: return "Privacy and data"
        case .replies: return "Replies"
        case .background: return "Background activity"
        case .setup: return "Setup and Memory"
        case .troubleshooting: return "Troubleshooting"
        }
    }

    var summary: String {
        switch self {
        case .models: return "Sampling, Auto-unload idle models, Model memory"
        case .privacy: return "Standing rules, what Harbor reads and learns, encrypted vault"
        case .replies: return "Reply details, Human-sounding replies, Mark mail drafted by Harbor"
        case .background: return "Mail history (up to a year)"
        case .setup: return "Setup again, Memory and Research"
        case .troubleshooting: return "Chat debug log, Report last reply, Reset settings to defaults, Reset Harbor"
        }
    }
}

/// The pages inside the Models section: the overview, then one page each for a
/// local app, a cloud provider, the setup guide and the advanced engine settings.
/// Saved, so settings reopen where they were left; the raw values are the ones the
/// Settings window wrote.
enum NotchModelsPage: String, CaseIterable {
    case overview = "assignments"
    case local, cloud, setup, advanced

    static let defaultsKey = "HarborModelsPane"

    static func saved(in defaults: UserDefaults = .standard) -> NotchModelsPage {
        defaults.string(forKey: defaultsKey).flatMap(NotchModelsPage.init(rawValue:)) ?? .overview
    }

    func save(in defaults: UserDefaults = .standard) { defaults.set(rawValue, forKey: Self.defaultsKey) }
}

/// Quick settings' one-line descriptions. Each keeps the states the service can
/// be in (waiting for confirmation, not confirmed) instead of guessing "off".
enum QuickSettingsText {
    /// The notch's Setup row: always there, unlike the menu bar's two-day Change Setup….
    static let setupHelp = "Open setup again to change permissions, Google, About you or open at login. "
        + "Your model stays as it is."

    /// "Mark mail drafted by Harbor" (Advanced › Replies): the line service/mail_mark.py adds.
    static let mailDraftedLineHelp = "Adds “Drafted with Harbor, an AI assistant.” under mail Harbor writes "
        + "for you. Mail you word yourself is left alone."

    /// The Extra tabs row's tooltip. Its title, subtitle and state line are WildcardTabs'.
    static let tabsHelp = "Choose up to two of Study, Meet and Ideate to sit after Ask, Brief and Day. "
        + "Your choice stays on this Mac."

        /// Full access's line: a status word ("On" shows amber) and the rest.
    static func fullAccess(on: Bool?, pending: Bool) -> (status: String?, rest: String) {
        if pending { return (nil, "Updating · waiting for confirmation…") }
        switch on {
        case true?: return ("On", "Commands and file changes run without asking")
        case false?: return ("Off", "Opt-in for power users · auto-runs routine commands and file changes")
        case nil: return (nil, "Not confirmed · Harbor may still act without asking")
        }
    }

    /// Asked in the row before Full access turns on. What runs without asking and
    /// what still asks follow service/safety/policy.py's Full access rules.
    static let fullAccessConfirmTitle = "Turn on Full access?"
    static let fullAccessConfirm = "Harbor will run commands on this Mac, change and move files, write drafts "
        + "and tidy your mailbox (archive, mark as read) without asking. It still asks before it sends "
        + "anything as you, changes your calendar or contacts, deletes a folder or many files at once, "
        + "runs AppleScript, a skill or an MCP tool, or touches saved sign-ins and keys. "
        + "You can turn it off here at any time."

    /// "Save power"'s line. Neutral wording in every state: it is a
    /// preference, not a warning (red/amber stays for status). `applies` is the
    /// service's word on whether anything can be capped on this engine: false
    /// with the person's own oMLX app or a remote-only setup, nil when it didn't
    /// say (an older service), which reads as it always has.
    static func saveWhenAway(on: Bool?, pending: Bool, applies: Bool? = nil) -> String {
        if pending { return "Updating · waiting for confirmation…" }
        if on != nil, applies == false { return saveWhenAwayNotActive }
        switch on {
        case true?: return "Uses less power, most of all on battery and while you're away"
        case false?: return "Harbor always runs at full speed"
        case nil: return "Not confirmed"
        }
    }

    static let saveWhenAwayNotActive = "Not active · only Harbor's built-in engine is capped"

    static let saveWhenAwayHelp = "Harbor's background work always runs its GPU at 10 W, plugged in too. "
        + "On battery, it caps the GPU at 15 W while it writes a chat reply or updates your Brief. After "
        + "10 minutes away from the keyboard and mouse, the Brief runs at 10 W too. The cap ends as soon as "
        + "that work is done. It's set only while other apps use little of the GPU, and lifts within about "
        + "a second when another app, like a game or a video, starts using more. Only Harbor's built-in "
        + "engine is capped; "
        + "with your own oMLX app, nothing is."

    /// "Save memory"'s line, neutral like Save power's.
    static func saveMemory(on: Bool?, pending: Bool, detail: SaveMemoryDetail? = nil) -> String {
        if pending { return "Updating · waiting for confirmation…" }
        if on != nil, let detail, !detail.applies {
            switch detail.whyNot {
            case "not_gemma"?: return "Not active · Harbor's chat model in oMLX isn't a Gemma"
            case "pinned"?: return "Not active · Harbor's chat model is pinned in oMLX"
            case "not_omlx"?: return "Not active · Harbor's chat model doesn't run in oMLX"
            default: return "Not active · oMLX isn't reporting this model's use"
            }
        }
        switch on {
        case true?:
            if detail?.otherApp == true { return "Keeping it loaded · another app used it recently" }
            return detail?.onOMLX == true
                ? "Frees Harbor's Gemma memory while you're not using it"
                : "Frees Harbor's model memory while you're not using it"
        case false?: return "Harbor's model stays loaded"
        case nil: return "Not confirmed"
        }
    }

    static let saveMemoryHelp = "Harbor's model takes memory while it's loaded. After 5 minutes without using "
        + "Harbor, or sooner when your Mac runs low on memory, Harbor unloads it so other apps get that "
        + "memory back. Research and Smart Search keep it loaded while they run. Opening Ask or the "
        + "Harbor window loads it again while you type; a question asked right away waits about 6 "
        + "seconds. While it's unloaded, the Brief and other background work catch up about once an "
        + "hour. Off keeps the model loaded, except after you close Harbor's panel with its X."

    /// The help for what Save memory can do right now. No reply yet: the general one.
    static func saveMemoryHelp(detail: SaveMemoryDetail?) -> String {
        guard let detail else { return saveMemoryHelp }
        if !detail.applies {
            switch detail.whyNot {
            case "not_gemma"?:
                return "This switch isn't freeing any memory right now. In your oMLX app, Save memory "
                    + "only unloads a Gemma chat model, and Harbor's chat model isn't one. It starts "
                    + "working if you choose a Gemma as Harbor's chat model."
            case "pinned"?:
                return "This switch isn't freeing any memory right now, because Harbor's chat model is "
                    + "pinned in your oMLX app. It starts working if you unpin it there."
            case "not_omlx"?:
                return "This switch isn't freeing any memory right now, because Harbor's chat model "
                    + "doesn't run in oMLX or Harbor's built-in engine, so Harbor has nothing to unload."
            default:
                return "This switch isn't freeing any memory right now. Harbor needs your oMLX app to "
                    + "report what the model is and when it was last used, so it never unloads a "
                    + "model another app is using, and it isn't reporting that."
            }
        }
        guard detail.onOMLX else { return saveMemoryHelp }
        return """
            Harbor's Gemma chat model takes memory while it's loaded. After 5 minutes without using Harbor, or \
            sooner when your Mac runs low on memory, Harbor unloads it from your oMLX app so other apps get \
            that memory back. Save memory only ever unloads that one model. It waits while another app \
            has used the model in the last 30 minutes. Research and Smart Search keep it loaded while \
            they run. Opening Ask or the Harbor window loads it again while you type, unless another model \
            is loaded in oMLX; a question asked right away waits about 6 seconds. While it's unloaded, \
            the Brief and other background work catch up about once an hour, unless another model is \
            loaded. Off keeps the model loaded, except after you close Harbor's panel with its X, unless \
            another app has used it in the last 30 minutes.
            """
    }

    /// Settings › Advanced › Models and memory › Auto-unload idle models. The timer never unloads the
    /// chat model (service/idle_unloader.py skips keep-warm models); Save memory
    /// does that, so the line says which models this is about.
    static func idleUnload(minutes: Double) -> String {
        let others = "Harbor's other models, like the one Smart Search uses,"
        return (minutes <= 0
                ? "Never. \(others) stay loaded until you unload them."
                : "Unloads \(others) after \(Int(minutes)) min unused.")
            + " The chat model follows Save memory instead."
    }

    static let idleUnloadSaveProblem = "Harbor couldn't save that change, so it's back to what it was. "
        + "Check that Harbor is running, then try again."

    /// Learn my routines' line, and the trailing "stays on this Mac" when
    /// nothing learned is sent anywhere.
    static func learning(enabled: Bool?, changing: Bool, status: String?,
                         remote: Bool, phraser: Bool) -> (text: String, local: String?) {
        if changing { return (status ?? "Updating · waiting for confirmation…", nil) }
        let sources = "From calendar, reminders and how you use Harbor"
        switch enabled {
        case nil: return ("Not confirmed · Harbor may still be learning", nil)
        case false?: return ("Off · no learning or nudges", nil)
        case true?:
            guard remote else { return (sources, "stays on this Mac") }
            return (sources + (phraser ? " · titles go to your inference server" : " · a summary goes to your inference server"), nil)
        }
    }

    /// The Daily Summary's line. Its two times set only this: the Brief itself
    /// updates across the working hours (briefUpdates).
    static func brief(pending: Bool, confirmed: Bool) -> String {
        if pending { return "Saving · waiting for confirmation…" }
        return confirmed ? "In Brief, and as a notification" : "Times not confirmed · check again"
    }

    static let dailySummaryHelp = "Sets when Harbor sends your Daily Summary each morning and evening. "
        + "It doesn't change when the Brief updates."

    /// How often the Brief updates (service/brief_pace.py, BUILDS_PER_DAY;
    /// tests/test_brief_pace.py holds the number to it). `hours` is "9 AM to 5 PM",
    /// or nil when the service didn't say.
    static func briefUpdates(hours: String?) -> String {
        "About 4 times a day, " + (hours ?? "across your working hours")
    }

    /// `times` is "9 AM, 1 PM and 5 PM".
    static func briefUpdates(chosen times: String) -> String { "At " + times }

    static let briefUpdatesHelp = "Automatic updates your Brief about 4 times a day, spread across your "
        + "working hours (Your hours, below). Or choose the times yourself. Either "
        + "way a chat comes first: an update that's due waits until you've stopped chatting for a few "
        + "minutes, and it's never skipped."

    /// Model memory's line, and how full the bar is (nil hides it): only from
    /// sizes the engine measured.
    static func memory(_ memory: ModelMemory?, physicalBytes: UInt64) -> (text: String, fraction: Double?) {
        guard let memory else { return ("Unloads models now · reloads on next ask", nil) }
        guard let first = memory.models.first else { return ("Not loaded", nil) }
        let name = shortName(first.id) + (memory.models.count > 1 ? " +\(memory.models.count - 1)" : "")
        guard let total = memory.totalBytes, total > 0 else { return ("\(name) · loaded · reloads on next ask", nil) }
        let fraction = physicalBytes > 0 ? min(1, Double(total) / Double(physicalBytes)) : nil
        return ("\(name) · \(gigabytes(total)) GB in use · reloads on next ask", fraction)
    }

    /// The Models page's line about the user's own oMLX while Harbor runs on its
    /// built-in engine (nil shows none). Only a model it reports loaded is memory
    /// in use; a running but empty server, or one that doesn't say, never warns.
    static func otherEngine(running: Bool, loaded: Bool?, modelBytes: Int64?) -> (text: String, warns: Bool)? {
        guard running else { return nil }
        switch loaded {
        case true?:
            let size = modelBytes.map { " (\(gigabytes($0)) GB)" } ?? ""
            return ("Your own oMLX also has a model loaded\(size); both engines use memory", true)
        case false?:
            return ("Your own oMLX is also running, with no model loaded", false)
        case nil:
            return ("Your own oMLX is also running", false)
        }
    }

    /// The Models page's line about the voice (audio) and picture (vision) encoders.
    static func encoders(_ residency: EncoderResidency?) -> String? {
        guard let residency, !residency.towers.isEmpty else { return nil }
        guard residency.onDemand else { return "Voice and picture encoders stay loaded with the model" }
        let label = ["audio": "voice", "vision": "pictures"]
        let loaded = residency.towers.filter(\.resident).map { tower in
            (label[tower.name] ?? tower.name) + (tower.bytes.map { " \(megabytes($0)) MB" } ?? "")
        }
        let after = residency.idleSeconds.map { " after \(max(1, Int(($0 / 60).rounded()))) min unused" } ?? " when unused"
        if loaded.isEmpty { return "Voice and picture encoders load when you use them; none in memory now" }
        return "Encoders in memory: \(loaded.joined(separator: ", ")); they leave\(after)"
    }

    /// Whole MB (10^6 bytes), as the engine's tower sizes are small.
    static func megabytes(_ bytes: Int64) -> String {
        String(Int((Double(bytes) / 1_000_000).rounded()))
    }

    /// "Ling-3.0-tiny-oQ6e" → "Ling"; "org/Mellum-2.1" → "Mellum".
    static func shortName(_ id: String) -> String {
        let base = id.split(separator: "/").last.map(String.init) ?? id
        let head = base.split(separator: "-").first.map(String.init) ?? base
        return head.isEmpty ? id : head
    }

    /// One decimal, in the GB Activity Monitor uses (2^30 bytes).
    static func gigabytes(_ bytes: Int64) -> String {
        String(format: "%.1f", Double(bytes) / 1_073_741_824)
    }

    /// A brief time pill: ("AM", "8:00").
    static func pill(_ hour: Int) -> (period: String, time: String) {
        let display = hour % 12 == 0 ? 12 : hour % 12
        return (hour < 12 ? "AM" : "PM", "\(display):00")
    }

    static func hourLabel(_ hour: Int) -> String {
        let display = hour % 12 == 0 ? 12 : hour % 12
        return "\(display) \(hour < 12 ? "AM" : "PM")"
    }
}

/// What Settings › Models offers in each role's menu: chat models only. The
/// Smart Search embedder and the reranker are roles in models.yaml and may be
/// installed, but a chat role that points at one can't answer.
enum RoleModelChoices {
    /// service/config/models.yaml's model for every text role. Offered only until
    /// the service reports its own models; change the two together.
    static let bundledDefault = "gemma-4-E4B-it-oQ4e-mtp"
    static let fallbackModels = [bundledDefault]
    static let fallbackRoles = [
        "fast": bundledDefault,
        "coding": bundledDefault,
        "reasoning": bundledDefault,
        "general": bundledDefault,
    ]
    /// Roles whose model no chat role can use.
    static let nonChatRoles = ["embedding", "reranker"]

    static func isChatModel(_ id: String, roles: [String: String] = [:]) -> Bool {
        let name = id.lowercased()
        if id.isEmpty || name.contains("embed") || name.contains("rerank") { return false }
        return !nonChatRoles.contains { roles[$0] == id }
    }

    /// The menu's models, sorted. A model a chat role already uses stays in the
    /// list. `keeping` is the menu's own selection: it is always listed, so the
    /// menu shows what is saved even when that was a wrong pick.
    static func choices(installed: [String], roles: [String: String], keeping: String? = nil) -> [String] {
        let saved = roles.filter { !nonChatRoles.contains($0.key) }.map { $0.value }
        // The bundled default is only for a service that reports nothing; a Mac
        // with its own models must not be offered a model it never installed.
        let known = installed.isEmpty && saved.allSatisfy({ $0.isEmpty }) ? fallbackModels : installed + saved
        var ids = Set(known.filter { isChatModel($0, roles: roles) })
        if let keeping, !keeping.isEmpty { ids.insert(keeping) }
        return ids.sorted()
    }

    /// Said under the menus when the service didn't save a pick.
    static let saveProblem = "Harbor couldn't save that model choice, so it's back to the one before. "
        + "Check that Harbor is running, then try again."
}

/// Settings › Models' two menus (user request 2026-11-21: "remove the old list and add these
/// two - general use and one for coding"). Each menu moves several roles in one save
/// (POST /config {"roles": …}); `research` is not one of them: it follows the coding model
/// unless it was given its own. Pure: the loader supplies the installed list and the roles.
enum ModelUseGroups {
    struct Group: Equatable, Identifiable {
        let id: String
        let title: String
        let detail: String
        /// The role the menu shows; the others follow it.
        let primary: String
        let roles: [String]
    }

    static let general = Group(id: "general", title: "General use",
                               detail: "Chat, Brief, mail, planning and tool use",
                               primary: "general", roles: ["general", "fast", "reasoning"])
    static let coding = Group(id: "coding", title: "Coding",
                              detail: "Writing and fixing code",
                              primary: "coding", roles: ["coding"])
    static let all = [general, coding]

    /// Listed first in the Coding menu when this Mac has them (the user's Qwen 3.5 9B).
    static let codingFirst = ["Qwen3.5-9B-oQ4e-mtp"]

    /// The menu's models: every chat model on this Mac (RoleModelChoices), with the Coding
    /// menu's suggestions first when they are installed.
    static func choices(_ group: Group, installed: [String], roles: [String: String],
                        keeping: String? = nil) -> [String] {
        let ids = RoleModelChoices.choices(installed: installed, roles: roles, keeping: keeping)
        guard group == coding else { return ids }
        let first = codingFirst.filter { ids.contains($0) }
        return first + ids.filter { !first.contains($0) }
    }

    /// What one pick saves. A role bound to the cloud or to a connected app keeps that binding.
    static func assignments(_ group: Group, model: String, keep: Set<String> = []) -> [String: String] {
        var out: [String: String] = [:]
        for role in group.roles where !keep.contains(role) || role == group.primary { out[role] = model }
        return out
    }

    /// The roles a connected local app holds, from its last saved reply. Super Model only
    /// pauses the app, so its roles stay its own and a pick must not rebind them.
    static func localAppRoles(connected: Bool, saved: Set<String>) -> Set<String> {
        connected ? saved : []
    }

    /// The menu's role runs on the local app (General/Agent follow General use), active or paused.
    static func onLocalApp(_ group: Group, localAppRoles: Set<String>) -> Bool {
        if group.primary == "general" {
            return localAppRoles.contains("agent") || localAppRoles.contains("general")
        }
        return localAppRoles.contains(group.primary)
    }
}

/// One standing rule from GET /permissions: an "Always allow" the person tapped on
/// a card, or an always-block. Settings › Privacy & Access lists them so each can
/// be seen and removed (service/safety/grants.py keeps them in ~/.moe/grants.json).
struct StandingRule: Identifiable, Equatable {
    let tool: String
    /// The folder, site, command or setting the rule is limited to. Empty means
    /// every action of that tool.
    let scope: String
    let allow: Bool
    /// The service's own line for a rule it keeps but no longer honours (a
    /// move rule saved before rc3), shown instead of what the rule covers.
    var note: String = ""

    var id: String { (allow ? "allow|" : "deny|") + tool + "|" + scope }

    /// "Always allow · every action", or "… · only ~/Documents" for a limited rule.
    var summary: String {
        if !note.isEmpty { return note }
        let kind = allow ? "Always allow" : "Always block"
        let covers = scope.isEmpty ? "every action" : "only " + scope
        return kind + " · " + covers
    }

    static let title = "Always allow rules"
    static let caption = "Answers you gave with Always allow on a card. Harbor doesn't ask before these, "
        + "in any chat. Remove a rule and Harbor checks that action the usual way again."
    static let noRules = "No rules. Harbor has nothing set to always allow or always block."
    static let checking = "Checking…"
    static let unread = "Couldn't read the rules. Check that Harbor is running."
    static let removeFailed = "Couldn't remove that rule. Try again."

    /// The reply's `grants`, sorted by tool. Nil when it can't be read, which is
    /// never shown as "no rules".
    static func parse(_ data: Data) -> [StandingRule]? {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let grants = object["grants"] as? [String: Any] else { return nil }
        var rules: [StandingRule] = []
        for (tool, value) in grants {
            guard let entry = value as? [String: Any] else { continue }
            for row in entry["allow"] as? [[String: Any]] ?? [] {
                rules.append(StandingRule(tool: tool, scope: row["scope"] as? String ?? "", allow: true,
                                          note: row["summary"] as? String ?? ""))
            }
            for row in entry["deny"] as? [[String: Any]] ?? [] {
                rules.append(StandingRule(tool: tool, scope: row["scope"] as? String ?? "", allow: false))
            }
        }
        return rules.sorted { ($0.tool, $0.scope, $0.id) < ($1.tool, $1.scope, $1.id) }
    }

    /// DELETE /permissions/{tool}?scope=…, which drops this one rule. The scope is
    /// always sent, empty too: without it the service drops every rule of the tool.
    func removeURL(base: URL) -> URL? {
        let plain = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
        guard !tool.isEmpty, let name = tool.addingPercentEncoding(withAllowedCharacters: plain),
              let value = scope.addingPercentEncoding(withAllowedCharacters: plain),
              var parts = URLComponents(url: base, resolvingAgainstBaseURL: false) else { return nil }
        let root = parts.percentEncodedPath.hasSuffix("/")
            ? String(parts.percentEncodedPath.dropLast()) : parts.percentEncodedPath
        parts.percentEncodedPath = root + "/permissions/" + name
        parts.percentEncodedQuery = "scope=" + value
        return parts.url
    }
}

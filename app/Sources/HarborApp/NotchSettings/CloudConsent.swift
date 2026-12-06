import Foundation

/// What a free Gemini API key's terms allow Google to do with what Harbor sends.
/// Said wherever a Gemini key is chosen and before everything goes to Gemini.
/// The EEA, Switzerland and the UK are left out because Google's terms treat
/// free keys there like paid ones (aistudio.google.com/docs/terms).
enum GeminiKeyTerms {
    static let freeTier = "On a free Gemini API key, outside the EEA, Switzerland and the UK, Google may use "
        + "what Harbor sends, including other people's mail and messages, to improve its products, and "
        + "people at Google may read it. Use a key from a project with billing turned on."
}

/// The yes to sending one kind of work to one cloud provider: Super Model, or a
/// cloud role (Reasoning, Coding, Research). Asked in place the first time that
/// kind is switched on for a provider, and again before a save that would send it
/// to a provider that hasn't had a yes. A kind an earlier version already switched on
/// is asked about when Harbor starts, and keeps going to that provider until answered.
/// Kept on this Mac (UserDefaults), one entry per provider and kind; switching a kind
/// off never asks.
enum CloudConsent {
    static let defaultsKey = "HarborCloudConsents"
    static let superModel = "super_model"

    /// The waits, in seconds, before Harbor looks again at the saved cloud settings when the
    /// launch question couldn't be decided: a cloud save was running, or the settings
    /// couldn't be read. About a minute and a half in all, then it waits for the service
    /// to come up again.
    static let lookAgainAfter: [Double] = [3, 6, 12, 24, 45]

    /// Said under the provider when OpenRouter is chosen: it passes requests on to
    /// the model's own provider, whose rules differ.
    static let openRouterNote = "OpenRouter passes what Harbor sends to the provider of the model you pick. "
        + "Harbor asks it to use only providers that don't keep or train on it; your OpenRouter privacy "
        + "settings can narrow that further."

    /// Who the provider is, for the yes: the kind of provider and the host it is pointed at.
    /// The endpoint can be edited under a preset, so a yes for one host never covers another.
    /// The service saves the kind and the URL, not the chip the person picked, and
    /// SettingsLoader.refreshCloud guesses the chip again from them, so the key can't use the
    /// chip: the OpenAI and OpenAI-compatible chips are one kind here.
    static func providerKey(preset: String, baseURL: String) -> String {
        let hostName = host(baseURL)
        return providerKind(preset: preset, host: hostName) + "|" + (hostName ?? baseURL.lowercased())
    }

    /// What the service tells apart, as refreshCloud reads it back: OpenRouter, the Gemini
    /// API (or Google's own host, which an earlier build saved as OpenAI-compatible) and
    /// any other OpenAI-compatible endpoint.
    private static func providerKind(preset: String, host: String?) -> String {
        if preset == "openrouter" { return "openrouter" }
        if preset == "gemini" || host == "generativelanguage.googleapis.com" { return "gemini" }
        return "openai-compatible"
    }

    /// The keys a yes for the same host was recorded under when the key held the chip. Only
    /// the OpenAI and custom chips are now one kind; OpenRouter and Gemini keep their keys.
    private static func legacyKeys(_ provider: String) -> [String] {
        guard let bar = provider.firstIndex(of: "|") else { return [] }
        let hostName = String(provider[provider.index(after: bar)...])
        guard provider.hasPrefix("openai-compatible|") || provider.hasPrefix("gemini|") else { return [] }
        return ["openai|" + hostName, "custom|" + hostName]
    }

    /// The provider's name, as the person picked it: the preset's label while the
    /// endpoint is the preset's own host, otherwise the host it is pointed at.
    static func providerName(preset: String, label: String?, presetBaseURL: String? = nil,
                             baseURL: String) -> String {
        if preset != "custom", let label, !label.isEmpty,
           presetBaseURL.map({ host($0) == host(baseURL) }) ?? true {
            return label
        }
        return host(baseURL) ?? "your cloud provider"
    }

    static func given(_ kind: String, provider: String, in defaults: UserDefaults = .standard) -> Bool {
        let saved = defaults.stringArray(forKey: defaultsKey) ?? []
        return ([provider] + legacyKeys(provider)).contains { saved.contains(entry(kind, $0)) }
    }

    static func record(_ kinds: [String], provider: String, in defaults: UserDefaults = .standard) {
        var saved = defaults.stringArray(forKey: defaultsKey) ?? []
        for kind in kinds where !saved.contains(entry(kind, provider)) { saved.append(entry(kind, provider)) }
        defaults.set(saved, forKey: defaultsKey)
    }

    /// The kinds switched on that this provider hasn't had a yes for, in a fixed order.
    static func missing(roles: Set<String>, superModel on: Bool, provider: String,
                        in defaults: UserDefaults = .standard) -> [String] {
        let kinds = (on ? [superModel] : []) + ["reasoning", "coding", "research"].filter { roles.contains($0) }
        return kinds.filter { !given($0, provider: provider, in: defaults) }
    }

    static func title(_ kinds: [String], provider: String) -> String {
        if kinds == [superModel] { return "Turn on Super Model with \(provider)?" }
        if kinds.count == 1, let kind = kinds.first { return "Send \(label(kind)) to \(provider)?" }
        return "Send this work to \(provider)?"
    }

    /// What each kind sends, the provider's terms, and the free Gemini key's terms
    /// when the provider is the Gemini API.
    static func message(_ kinds: [String], provider: String, gemini: Bool, place: String = "here") -> String {
        var lines = kinds.map { sends($0, provider: provider) }
        lines.append("\(provider)'s terms for your API key apply, and it may charge for what you use. "
                     + "Switch it off \(place) at any time.")
        if gemini { lines.append(GeminiKeyTerms.freeTier) }
        return lines.joined(separator: " ")
    }

    /// The same question about kinds that were already on before Harbor asked:
    /// says so, and that `off` (the button that says no) switches them off. Asked when
    /// Harbor starts (AppDelegate.askAboutCloudKindsAlreadyOn) and on Settings › Models.
    static func existingMessage(_ message: String, count: Int, off: String = "Cancel") -> String {
        count > 1
            ? "These were switched on before Harbor asked. " + message + " \(off) switches them off and saves."
            : "This was switched on before Harbor asked. " + message + " \(off) switches it off and saves."
    }

    private static func sends(_ kind: String, provider: String) -> String {
        switch kind {
        case superModel:
            return "Super Model sends your questions to \(provider) when an automatic check finds them "
                + "non-sensitive, with the public web results Harbor found for them. The check keeps "
                + "requests it detects as private on this Mac, but it can miss something."
        case "research":
            return "Harbor Research sends your research questions, its web searches and the text of the "
                + "pages it fetches to \(provider) to plan, pull out facts and write up what it found."
        case "coding":
            // service/research/orchestrator.py runs Research on the Coding role when
            // Research has no model of its own.
            return "Coding prompts and the conversation so far, which can include mail, messages "
                + "and files Harbor quoted, go to \(provider). Harbor Research also uses it unless "
                + "Research has its own model, so research questions, web searches and fetched page "
                + "text go to \(provider) too."
        default:
            return "\(label(kind)) prompts and the conversation so far, which can include mail, messages "
                + "and files Harbor quoted, go to \(provider)."
        }
    }

    private static func label(_ kind: String) -> String {
        ["reasoning": "Reasoning", "coding": "Coding", "research": "Research", superModel: "Super Model"][kind] ?? kind
    }

    private static func entry(_ kind: String, _ provider: String) -> String { provider + "#" + kind }

    private static func host(_ baseURL: String) -> String? {
        guard let host = URLComponents(string: baseURL.trimmingCharacters(in: .whitespacesAndNewlines))?.host,
              !host.isEmpty else { return nil }
        return host.lowercased()
    }
}

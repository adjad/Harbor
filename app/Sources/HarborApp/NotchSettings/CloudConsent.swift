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
/// to a provider that hasn't had a yes. Kept on this Mac (UserDefaults), one entry
/// per provider and kind; switching a kind off never asks.
enum CloudConsent {
    static let defaultsKey = "HarborCloudConsents"
    static let superModel = "super_model"

    /// Said under the provider when OpenRouter is chosen: it passes requests on to
    /// the model's own provider, whose rules differ.
    static let openRouterNote = "OpenRouter passes what Harbor sends to the provider of the model you pick, "
        + "and whether they keep it or train on it differs by provider. Your OpenRouter privacy settings "
        + "decide which providers it may use."

    /// Who the provider is, for the yes: the preset's id, or the host of a custom endpoint.
    static func providerKey(preset: String, baseURL: String) -> String {
        guard preset == "custom" else { return preset }
        return "custom|" + (host(baseURL) ?? baseURL.lowercased())
    }

    /// The provider's name, as the person picked it: the preset's label, or the host.
    static func providerName(preset: String, label: String?, baseURL: String) -> String {
        if preset != "custom", let label, !label.isEmpty { return label }
        return host(baseURL) ?? "your cloud provider"
    }

    static func given(_ kind: String, provider: String, in defaults: UserDefaults = .standard) -> Bool {
        (defaults.stringArray(forKey: defaultsKey) ?? []).contains(entry(kind, provider))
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
    static func message(_ kinds: [String], provider: String, gemini: Bool) -> String {
        var lines = kinds.map { sends($0, provider: provider) }
        lines.append("\(provider)'s terms for your API key apply, and it may charge for what you use. "
                     + "Switch it off here at any time.")
        if gemini { lines.append(GeminiKeyTerms.freeTier) }
        return lines.joined(separator: " ")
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

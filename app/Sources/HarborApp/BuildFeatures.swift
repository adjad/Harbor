import Foundation

/// What this build of Harbor includes, read once from the build itself (its Info.plist,
/// written by build-support/pipeline.py), never from the environment. The service reads
/// the same fact from build_features.json in its own folder (service/build_features.py).
enum BuildFeatures {
    /// WhatsApp: its reader (WhatsAppReader), its Send (WhatsAppSender) and its words in
    /// Settings › Apps. WhatsApp's terms may not allow Harbor's automated sending, so a
    /// pipeline build has it only when built with --with-whatsapp (HarborWhatsAppEnabled
    /// true). A run without the pipeline's Info.plist (`swift build` / `swift run`, and the
    /// contract checks) keeps it, as a source checkout of the service does. Contract checks
    /// set it.
    nonisolated(unsafe) static var whatsApp: Bool = decideWhatsApp(info: Bundle.main.infoDictionary ?? [:])

    /// Three-state WhatsApp build capability: "off" | "read_only" | "read_and_send".
    /// Read-only allows 100% local SQLite indexing (ChatStorage.sqlite via Full Disk Access)
    /// while refusing Accessibility-driven sending.
    nonisolated(unsafe) static var whatsAppMode: String = decideWhatsAppMode(info: Bundle.main.infoDictionary ?? [:])

    /// Whether Accessibility-driven WhatsApp sending is permitted in this build.
    static var whatsAppSend: Bool { whatsApp && whatsAppMode == "read_and_send" }

    /// Whether this packaged bundle ships a built-in Google OAuth Desktop client
    /// (PKCE S256, zero client secret required).
    nonisolated(unsafe) static var googleOAuthClient: Bool = decideGoogleOAuthClient(info: Bundle.main.infoDictionary ?? [:])

    /// The key when it is there. Without it: on only when this is not a pipeline bundle;
    /// every pipeline Info.plist carries HarborSourceCommit, so a pipeline bundle without
    /// the key (built before the switch existed) counts as off.
    static func decideWhatsApp(info: [String: Any]) -> Bool {
        decideWhatsAppMode(info: info) != "off"
    }

    static func decideWhatsAppMode(info: [String: Any]) -> String {
        if let raw = info["HarborWhatsAppMode"] as? String,
           ["off", "read_only", "read_and_send"].contains(raw) {
            return raw
        }
        if let value = info["HarborWhatsAppEnabled"] {
            return (value as? Bool == true) ? "read_and_send" : "off"
        }
        return info["HarborSourceCommit"] == nil ? "read_and_send" : "off"
    }

    static func decideGoogleOAuthClient(info: [String: Any]) -> Bool {
        (info["HarborGoogleOAuthClient"] as? Bool) == true
    }
}

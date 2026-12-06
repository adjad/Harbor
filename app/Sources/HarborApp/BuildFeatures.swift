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

    /// The key when it is there. Without it: on only when this is not a pipeline bundle;
    /// every pipeline Info.plist carries HarborSourceCommit, so a pipeline bundle without
    /// the key (built before the switch existed) counts as off.
    static func decideWhatsApp(info: [String: Any]) -> Bool {
        if let value = info["HarborWhatsAppEnabled"] { return value as? Bool == true }
        return info["HarborSourceCommit"] == nil
    }
}

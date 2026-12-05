import SwiftUI

/// Asks once per host before any Cloud chat goes to a provider, naming the host. Attached to the
/// chat and to Settings, since either can be on screen when Cloud is picked. For a preset's host
/// it links that provider's privacy policy; a custom host gets no link, since Harbor can't know
/// whose policy applies. The yes can be taken back in Settings → Cloud.
struct CloudConsentDialog: ViewModifier {
    @Environment(AppModel.self) private var model
    @Environment(\.openURL) private var openURL

    func body(content: Content) -> some View {
        let host = model.cloudConsentHost
        let policy = host.flatMap { CloudSettings.privacyPolicy(forHost: $0) }
        content.confirmationDialog(
            "Send Cloud chats to \(host ?? "this provider")?",
            isPresented: Binding(get: { model.cloudConsentHost != nil },
                                 set: { if !$0 { model.cloudConsentHost = nil } }),
            titleVisibility: .visible
        ) {
            Button("Allow") { model.allowCloud(host) }
            if let policy {
                // Opens the browser; Harbor asks again before the next Cloud chat.
                Button("Read \(policy.name)'s privacy policy") { openURL(policy.url) }
            }
            Button("Cancel", role: .cancel) { model.cloudConsentHost = nil }
        } message: {
            Text("What you type in Cloud chats, with the recent messages of the same chat, goes to \(host ?? "the provider") and is handled under its terms and privacy policy. iPhone mode keeps chats on this phone. You can take this back in Settings → Cloud.")
        }
    }
}

extension View {
    func cloudConsentDialog() -> some View { modifier(CloudConsentDialog()) }
}

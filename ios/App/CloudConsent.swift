import SwiftUI

/// Asks once per host before any Cloud chat goes to a provider, naming the host. Attached to the
/// chat and to Settings, since either can be on screen when Cloud is picked.
struct CloudConsentDialog: ViewModifier {
    @Environment(AppModel.self) private var model

    func body(content: Content) -> some View {
        let host = model.cloudConsentHost
        content.confirmationDialog(
            "Send Cloud chats to \(host ?? "this provider")?",
            isPresented: Binding(get: { model.cloudConsentHost != nil },
                                 set: { if !$0 { model.cloudConsentHost = nil } }),
            titleVisibility: .visible
        ) {
            Button("Allow") { model.allowCloud(host) }
            Button("Cancel", role: .cancel) { model.cloudConsentHost = nil }
        } message: {
            Text("What you type in Cloud chats, with the recent messages of the same chat, goes to \(host ?? "the provider") and is handled under its terms and privacy policy. iPhone mode keeps chats on this phone.")
        }
    }
}

extension View {
    func cloudConsentDialog() -> some View { modifier(CloudConsentDialog()) }
}

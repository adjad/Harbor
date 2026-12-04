import SwiftUI

/// SLOT for the "People can ask Harbor" card in Settings › Apps: the delegate
/// builder replaces this file (and only this file) with the real card. It sits
/// under the platform cards and gets the same PlatformsModel, so it can tell
/// which delegate-capable platforms (PlatformInfo.delegate) are connected.
/// Until then it shows nothing.
struct NotchAppsDelegateSlot: View {
    @ObservedObject var apps: PlatformsModel
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    var body: some View {
        EmptyView()
    }
}

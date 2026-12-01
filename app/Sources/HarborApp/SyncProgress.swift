import Foundation

// Live, observable sync/build progress, shown in Settings › Advanced's
// Background activity (NotchSettingsAdvanced). A standalone singleton rather
// than living on OverlayModel: the scan that drives it runs outside any view,
// and this is simple enough not to need threading through.
//
// Mutated by MailReader.syncHistory(), which updates `mailHistoryFraction`
// directly as its batch loop progresses (Swift-local — no backend round trip
// needed, since the scan itself runs in this same process).
// All mutations must happen on the main actor (SwiftUI @Published requires
// it) — background callers hop over via `Task { @MainActor in ... }`.
@MainActor
final class SyncProgress: ObservableObject {
    static let shared = SyncProgress()
    private init() {}

    // nil = not currently running.
    @Published var mailHistoryFraction: Double? = nil
    @Published var mailHistoryLastSynced: Date? = nil
}

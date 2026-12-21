import SwiftUI
import UIKit
import UserNotifications

@main
struct HarborPhoneApp: App {
    @State private var model = AppModel()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .preferredColorScheme(.dark)
                .tint(Theme.teal)
                // Opening a `harbor-pair://` link (e.g. scanning the Mac's code with Camera) offers to pair.
                .onOpenURL { url in try? model.offerPairing(from: url.absoluteString) }
                .alert("Pair with \(model.pairingOffer?.macName ?? "your Mac")?",
                       isPresented: Binding(get: { model.pairingOffer != nil }, set: { if !$0 { model.pairingOffer = nil } })) {
                    Button("Pair") { model.confirmPairing() }
                    Button("Cancel", role: .cancel) { model.pairingOffer = nil }
                } message: {
                    Text("This iPhone will connect to Harbor on your Mac (\(model.pairingOffer?.transportSummary ?? "private connection") at \(model.pairingOffer?.addressDescription ?? "?")) and can use that Mac's mail, calendar and tools. If that Mac is set to use a cloud model, it may send your requests there. Pair only with a code you just made on your own Mac.")
                }
                .task {
                    // Local approval notifications show while Harbor is open; a tap opens Approvals.
                    let continuity = model.continuity
                    ApprovalNotificationDelegate.shared.onOpen = { continuity.selectedTab = .approvals }
                    UNUserNotificationCenter.current().delegate = ApprovalNotificationDelegate.shared
                    await model.refreshMac()
                }
                .onReceive(NotificationCenter.default.publisher(for: UIApplication.didReceiveMemoryWarningNotification)) { _ in
                    model.didReceiveMemoryWarning()
                }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background {
                model.didEnterBackground()
                model.continuity.didEnterBackground()
            }
            if phase == .active {
                if model.engine == .mac { Task { await model.refreshMac() } }
                model.continuity.didBecomeActive()
            }
        }
    }
}

import AppKit
import Foundation
#if canImport(Sparkle)
import Sparkle
#endif

/// Pure configuration checks for Sparkle EdDSA auto-updates.
///
/// Enforces Harbor's zero-telemetry and signing invariants:
/// - `SUFeedURL` must be an HTTPS URL
/// - `SUPublicEDKey` must be non-empty (Ed25519 signature verification)
/// - `SUEnableSystemProfiling` must be explicitly false (zero vendor telemetry)
/// - `SUEnableJavaScript` must be explicitly false (no JS in release notes)
enum HarborUpdatePolicy {
    static let automaticChecksDefaultsKey = "SUEnableAutomaticChecks"

    static func isBundleConfigured(info: [String: Any]?) -> Bool {
        guard let info else { return false }
        guard let feedRaw = info["SUFeedURL"] as? String,
              let feedURL = URL(string: feedRaw.trimmingCharacters(in: .whitespacesAndNewlines)),
              feedURL.scheme?.lowercased() == "https",
              let host = feedURL.host, !host.isEmpty else {
            return false
        }
        guard let key = (info["SUPublicEDKey"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
              !key.isEmpty else {
            return false
        }
        if let profiling = info["SUEnableSystemProfiling"] as? Bool, profiling {
            return false
        }
        if let js = info["SUEnableJavaScript"] as? Bool, js {
            return false
        }
        return true
    }
}

/// Manages Sparkle EdDSA auto-updates for Harbor.
///
/// Wraps `SPUStandardUpdaterController` and hooks `updaterWillRelaunchApplication`
/// so Harbor cleanly lifts any GPU power cap (`POST /v1/harbor/gpu-power/lift`),
/// shuts down the bundled oMLX engine, stops the phone gateway, and stops the
/// Python backend (`SIGTERM`, 5 s window) before Sparkle relaunches the new build.
@MainActor
final class UpdateController: NSObject, ObservableObject {
    static let shared = UpdateController()

    @Published var automaticallyChecksForUpdates: Bool {
        didSet {
            guard oldValue != automaticallyChecksForUpdates else { return }
            UserDefaults.standard.set(automaticallyChecksForUpdates, forKey: HarborUpdatePolicy.automaticChecksDefaultsKey)
            #if canImport(Sparkle)
            updaterController?.updater.automaticallyChecksForUpdates = automaticallyChecksForUpdates
            #endif
        }
    }

    @Published private(set) var isConfigured = false
    @Published private(set) var lastStatusNote: String?

    private var onWillRelaunch: (() -> Void)?
    #if canImport(Sparkle)
    private var updaterController: SPUStandardUpdaterController?
    #endif

    override init() {
        if UserDefaults.standard.object(forKey: HarborUpdatePolicy.automaticChecksDefaultsKey) != nil {
            self.automaticallyChecksForUpdates = UserDefaults.standard.bool(
                forKey: HarborUpdatePolicy.automaticChecksDefaultsKey
            )
        } else {
            self.automaticallyChecksForUpdates = true
        }
        super.init()
    }

    /// Initialize Sparkle once Harbor has launched and wire the graceful pre-relaunch hook.
    func configure(onWillRelaunch: @escaping () -> Void) {
        self.onWillRelaunch = onWillRelaunch
        let info = Bundle.main.infoDictionary
        let runningAsApp = Bundle.main.bundleURL.pathExtension == "app"
        let configured = runningAsApp && HarborUpdatePolicy.isBundleConfigured(info: info)
        self.isConfigured = configured

        #if canImport(Sparkle)
        guard configured, updaterController == nil else { return }
        let controller = SPUStandardUpdaterController(
            startingUpdater: true,
            updaterDelegate: self,
            userDriverDelegate: nil
        )
        controller.updater.automaticallyChecksForUpdates = automaticallyChecksForUpdates
        self.updaterController = controller
        #endif
    }

    var canCheckForUpdates: Bool {
        #if canImport(Sparkle)
        if let updater = updaterController?.updater {
            return updater.canCheckForUpdates
        }
        #endif
        return isConfigured
    }

    func checkForUpdates() {
        lastStatusNote = nil
        #if canImport(Sparkle)
        if let controller = updaterController {
            NSApp.activate(ignoringOtherApps: true)
            controller.checkForUpdates(nil)
            return
        }
        #endif
        lastStatusNote = "Automatic updates are active in signed release builds of Harbor."
    }

    /// Invoked by Sparkle right before terminating Harbor to install an update.
    /// Exposed internally for verification.
    func handleWillRelaunchApplication() {
        onWillRelaunch?()
    }
}

#if canImport(Sparkle)
extension UpdateController: SPUUpdaterDelegate {
    nonisolated func updaterWillRelaunchApplication(_ updater: SPUUpdater) {
        if Thread.isMainThread {
            MainActor.assumeIsolated {
                self.handleWillRelaunchApplication()
            }
        } else {
            DispatchQueue.main.sync {
                MainActor.assumeIsolated {
                    self.handleWillRelaunchApplication()
                }
            }
        }
    }
}
#endif

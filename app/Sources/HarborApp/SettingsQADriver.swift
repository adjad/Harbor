#if HARBOR_SETTINGS_QA
import AppKit
import Foundation
import SwiftUI
import Vision

@MainActor
enum SettingsQADriver {
    private static var checks = 0

    private static func require(_ condition: Bool, _ message: String) throws {
        guard condition else { throw Failure.check(message) }
        checks += 1
    }

    private enum Failure: LocalizedError {
        case check(String)
        var errorDescription: String? {
            if case let .check(message) = self { return message }
            return nil
        }
    }

    private static func setMode(_ mode: String) async throws {
        var request = URLRequest(url: SettingsQAEnvironment.baseURL.appendingPathComponent("__qa/mode"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: ["mode": mode])
        let (_, response) = try await URLSession.shared.data(for: request)
        try require((response as? HTTPURLResponse)?.statusCode == 200, "Fixture mode \(mode) failed")
    }

    private static func waitForWrite(_ active: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(8)
        while active() && Date() < deadline {
            try await Task.sleep(nanoseconds: 50_000_000)
        }
        try require(!active(), "Settings write timed out")
    }

    private static func credentialCount() throws -> Int {
        try SettingsQAEnvironment.credentials().count
    }

    private static func saveScreenshot(_ window: NSWindow) throws -> URL {
        guard let view = window.contentView else {
            throw Failure.check("Could not capture the QA Settings window")
        }
        // The page's whole height, as the notch's scroll would hold it.
        window.setContentSize(view.fittingSize)
        view.layoutSubtreeIfNeeded()
        guard let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else {
            throw Failure.check("Could not capture the QA Settings window")
        }
        view.cacheDisplay(in: view.bounds, to: bitmap)
        guard let png = bitmap.representation(using: .png, properties: [:]) else {
            throw Failure.check("Could not encode the QA Settings window")
        }
        let url = SettingsQAEnvironment.home.appendingPathComponent("settings.png")
        try png.write(to: url)
        return url
    }

    /// The panel's content width: the standard 640 pt notch panel less its 22 pt sides.
    private static let pageWidth: CGFloat = 596
    /// The Models section reads nothing from it; one is kept for the whole run.
    private static let overlay = OverlayModel(loadDebugMode: { false }, saveDebugMode: { _ in })

    /// Settings › Models on one of its pages, as the notch draws it: the section's own
    /// view at the panel's width on its black surface. The page comes from the preset,
    /// so nothing reads or writes the saved page. Nothing here refreshes the loader by
    /// itself; the engine rows and Gemini's switch read their own routes as they appear.
    static func modelsPage(_ page: NotchModelsPage, loader: SettingsLoader,
                           setup: SetupGuideModel? = nil) -> some View {
        NotchSettingsModels(model: overlay, settings: loader, setup: setup, refreshes: true,
                            preset: NotchSettingsPreset(modelsPage: page))
            .frame(width: pageWidth, alignment: .topLeading)
            .fixedSize(horizontal: false, vertical: true)
            .padding(EdgeInsets(top: 18, leading: 22, bottom: 16, trailing: 22))
            .background(Theme.surface)
            .environment(\.colorScheme, .dark)
            .defaultAppStorage(SettingsQAEnvironment.defaults)
    }

    /// Every Models page after the checks, for a look: the overview, Local app and
    /// Cloud on the loader the checks drove, and Setup guide on a fixture guide whose
    /// own requests are all refused (NotchQASetup).
    private static func saveModelsRenders(loader: SettingsLoader) async throws {
        let host = NSWindow(contentRect: NSRect(x: 120, y: 60, width: pageWidth + 44, height: 760),
                            styleMask: [.titled, .closable], backing: .buffered, defer: false)
        host.isReleasedWhenClosed = false
        host.makeKeyAndOrderFront(nil)
        defer { host.close() }
        let setup = NotchQASetup.model(NotchQASetup.status())
        for page in NotchModelsPage.allCases {
            host.contentView = NSHostingView(rootView: modelsPage(page, loader: loader,
                                                                  setup: page == .setup ? setup : nil))
            try await Task.sleep(nanoseconds: 700_000_000)
            guard let view = host.contentView else {
                throw Failure.check("Could not capture the Models \(page.rawValue) render")
            }
            host.setContentSize(view.fittingSize)
            view.layoutSubtreeIfNeeded()
            guard let bitmap = view.bitmapImageRepForCachingDisplay(in: view.bounds) else {
                throw Failure.check("Could not capture the Models \(page.rawValue) render")
            }
            view.cacheDisplay(in: view.bounds, to: bitmap)
            let name = page == .overview ? "overview" : page.rawValue
            try bitmap.representation(using: .png, properties: [:])?.write(
                to: SettingsQAEnvironment.home.appendingPathComponent("settings-models-\(name).png"))
        }
    }

    private static func visibleText(in image: URL) throws -> String {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        try VNImageRequestHandler(url: image).perform([request])
        return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
            .joined(separator: " ")
    }

    static func run(loader: SettingsLoader, window: NSWindow) async {
        let phase = ProcessInfo.processInfo.environment["HARBOR_SETTINGS_QA_PHASE"] ?? "first"
        let reportURL = SettingsQAEnvironment.home.appendingPathComponent("qa-\(phase)-report.json")
        var report: [String: Any] = [
            "phase": phase,
            "pid": ProcessInfo.processInfo.processIdentifier,
            "bundle_id": Bundle.main.bundleIdentifier ?? "",
            "bundle_path": Bundle.main.bundleURL.path,
            "fixture_home": SettingsQAEnvironment.home.path,
            "fixture_endpoint": SettingsQAEnvironment.baseURL.absoluteString,
        ]
        do {
            try require(Bundle.main.bundleIdentifier == "com.harbor.settings-qa",
                        "Wrong QA bundle identity")
            try await Task.sleep(nanoseconds: 350_000_000)
            if phase == "first" {
                try await firstPhase(loader: loader, window: window)
            } else if phase == "restart" {
                try await restartPhase(loader: loader)
            } else {
                throw Failure.check("Unexpected QA phase")
            }
            report["status"] = "PASS"
        } catch {
            report["status"] = "FAIL"
            report["error"] = error.localizedDescription
        }
        report["checks"] = checks
        report["credentials"] = (try? credentialCount()) ?? -1
        report["cloud_unknown"] = loader.cloudStateUnknown
        report["local_unknown"] = loader.localProviderStateUnknown
        report["cloud_status"] = loader.cloudStatus
        report["local_status"] = loader.localProviderStatus
        let data = try? JSONSerialization.data(withJSONObject: report, options: [.prettyPrinted, .sortedKeys])
        try? data?.write(to: reportURL, options: .atomic)
    }

    private static func firstPhase(loader: SettingsLoader, window: NSWindow) async throws {
        try await setMode("reset")
        await loader.refreshCloud()
        _ = await loader.refreshLocalProvider()
        try require(!loader.cloudStateUnknown && !loader.cloudConnected, "Baseline Cloud state unknown")

        loader.cloudModelID = "qa-model"
        loader.cloudRoles = ["reasoning"]
        loader.cloudAPIKey = "synthetic-key-1"
        try await setMode("pre_reject")
        loader.connectCloud()
        try await waitForWrite { loader.cloudSaving }
        try require(try credentialCount() == 0, "Pre-save rejection left staged key")
        try require(!loader.cloudConnected && !loader.cloudStateUnknown,
                    "Pre-save rejection was reported as connected or unknown")

        loader.cloudAPIKey = "synthetic-key-1"
        try await setMode("post_500")
        loader.connectCloud()
        try await waitForWrite { loader.cloudSaving }
        try require(try credentialCount() == 1, "Post-save error deleted referenced key")
        try require(loader.cloudConnected && !loader.cloudStateUnknown,
                    "Post-save error did not recover saved Cloud state")
        try require(loader.cloudStatus.localizedCaseInsensitiveContains("test failed"),
                    "Explicit post-save error was falsely reported as a successful test")
        try await setMode("cloud_same_binding_500")
        loader.connectCloud()
        try await waitForWrite { loader.cloudSaving }
        try require(loader.cloudConnected && !loader.cloudStateUnknown
                    && loader.savedCloudRoles == ["reasoning"]
                    && (try credentialCount()) == 1,
                    "Same-binding Cloud error lost the saved binding or its key")
        try require(loader.cloudStatus.localizedCaseInsensitiveContains("test failed")
                    && !loader.cloudStatus.localizedCaseInsensitiveContains("recovered"),
                    "Same-binding Cloud HTTP error was falsely reported as a completed test")
        try await setMode("pre_reject")
        loader.connectCloud()
        try await waitForWrite { loader.cloudSaving }
        try require(loader.cloudStatus.localizedCaseInsensitiveContains("test failed")
                    && (try credentialCount()) == 1,
                    "Failed re-test of unchanged saved config was falsely reported connected")
        loader.cloudModelID = "qa-model-2"
        try await setMode("cloud_partial_post")
        loader.connectCloud()
        try await waitForWrite { loader.cloudSaving }
        try require(loader.cloudConnected && !loader.cloudStateUnknown
                    && loader.cloudTestOutcomeUnknown
                    && loader.cloudStatus.localizedCaseInsensitiveContains("could not be confirmed")
                    && (try credentialCount()) == 1,
                    "Changed-binding partial Cloud POST was falsely reported as tested or lost its key")
        loader.cloudRoles = ["coding"]
        try require(loader.savedCloudRoles == ["reasoning"], "Draft roles replaced saved roles")

        try await setMode("partial_cloud_get")
        await loader.refreshCloud()
        try require(loader.cloudStateUnknown && (try credentialCount()) == 1,
                    "Partial Cloud GET changed known state or removed key")
        try await setMode("empty_cloud_identity")
        await loader.refreshCloud()
        try require(loader.cloudStateUnknown && (try credentialCount()) == 1,
                    "Empty live Cloud credential identity removed key or became known")
        try await setMode("normal")
        await loader.refreshCloud()
        try require(!loader.cloudStateUnknown, "Complete Cloud GET did not recover state")

        loader.localProviderBaseURL = SettingsQAEnvironment.baseURL.absoluteString
        loader.localProviderModelID = "qa-local"
        loader.localProviderRoles = ["reasoning"]
        try await setMode("local_post_500")
        loader.connectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(loader.localProviderSavedAssigned && !loader.localProviderStateUnknown,
                    "Post-save Local error did not recover Reasoning assignment")
        try require(loader.localProviderStatus.localizedCaseInsensitiveContains("recovered")
                    && !loader.localProviderStatus.localizedCaseInsensitiveContains("test failed"),
                    "Newly committed Local binding after HTTP 500 was not reported as recovered")
        loader.connectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(loader.localProviderSavedAssigned && !loader.localProviderStateUnknown,
                    "Same-binding Local HTTP 500 lost the confirmed saved assignment")
        try require(loader.localProviderStatus.localizedCaseInsensitiveContains("could not confirm")
                    && !loader.localProviderStatus.localizedCaseInsensitiveContains("recovered")
                    && !loader.localProviderStatus.localizedCaseInsensitiveContains("test failed"),
                    "Same-binding Local HTTP 500 was treated as proven success or rejection")
        loader.localProviderRoles = []
        try require(loader.localProviderSavedAssigned,
                    "Local draft role removed saved Reasoning assignment")
        loader.localProviderRoles = ["reasoning"]
        try await setMode("local_partial_post")
        loader.connectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(loader.localProviderSavedAssigned && !loader.localProviderStateUnknown,
                    "Partial Local POST was not reconciled through complete GET")

        try await setMode("local_pre_reject")
        loader.connectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(loader.localProviderSavedAssigned && !loader.localProviderStateUnknown,
                    "Rejected re-test erased the previously saved Local binding")
        try require(loader.localProviderStatus.localizedCaseInsensitiveContains("test failed")
                    && !loader.localProviderStatus.localizedCaseInsensitiveContains("recovered"),
                    "Rejected unchanged Local re-test was falsely reported as recovered success")

        try await setMode("local_delete_500")
        loader.disconnectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(!loader.localProviderConnected && !loader.localProviderStateUnknown,
                    "Post-disable Local error did not recover disabled state")

        try await setMode("normal")
        loader.localProviderBaseURL = SettingsQAEnvironment.baseURL.absoluteString
        loader.localProviderModelID = "qa-local"
        loader.localProviderRoles = ["reasoning"]
        loader.connectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(loader.localProviderSavedAssigned, "Local rebind failed")
        try await setMode("local_bad_delete_2xx")
        loader.disconnectLocalProvider()
        try await waitForWrite { loader.localProviderSaving }
        try require(loader.localProviderSavedAssigned,
                    "Enabled Local DELETE response erased saved Reasoning assignment")

        try await setMode("local_partial_get")
        _ = await loader.refreshLocalProvider()
        try require(loader.localProviderStateUnknown, "Partial Local GET did not show unknown")
        try await Task.sleep(nanoseconds: 300_000_000)
        let screenshot = try saveScreenshot(window)
        let text = try visibleText(in: screenshot)
        try require(text.localizedCaseInsensitiveContains("Assignment unknown"),
                    "Assignment unknown is missing from rendered Settings window: \(text.prefix(300))")
        // The engine row: its two engines are chips, so both names render.
        try require(text.localizedCaseInsensitiveContains("Built-in engine")
                    && text.localizedCaseInsensitiveContains("My installed oMLX")
                    && text.localizedCaseInsensitiveContains("both engines use memory"),
                    "Engine section is missing from rendered Settings window: \(text.prefix(300))")
        try await saveModelsRenders(loader: loader)

        try await setMode("ambiguous")
        loader.cloudAPIKey = "synthetic-key-2"
        loader.connectCloud()
        try await waitForWrite { loader.cloudSaving }
        try require(loader.cloudStateUnknown && (try credentialCount()) == 2,
                    "Ambiguous GET did not preserve staged key and unknown state")
        try require(SettingsQAEnvironment.pendingStore.string(forKey: "HarborPendingCloudCredentialName") != nil,
                    "Ambiguous Cloud operation did not persist pending metadata")
    }

    private static func restartPhase(loader: SettingsLoader) async throws {
        try await setMode("normal")
        await loader.refreshCloud()
        _ = await loader.refreshLocalProvider()
        try require(!loader.cloudStateUnknown && loader.cloudConnected,
                    "Restart did not reconcile saved Cloud state")
        try require(try credentialCount() == 1,
                    "Restart did not retire the previously referenced synthetic key")
        try require(SettingsQAEnvironment.pendingStore.string(forKey: "HarborPendingCloudCredentialName") == nil,
                    "Restart did not clear pending metadata")
        try require(!loader.localProviderStateUnknown && loader.localProviderConnected
                    && loader.localProviderActive && loader.localProviderSavedAssigned,
                    "Restart did not recover the saved Local Reasoning assignment")
        try require(loader.localProviderBaseURL == SettingsQAEnvironment.baseURL.absoluteString
                    && loader.localProviderModelID == "qa-local",
                    "Restart did not restore the saved Local endpoint and model")
    }
}
#endif

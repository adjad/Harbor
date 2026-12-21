import AppKit
import SwiftUI

/// Settings › General › About Harbor footer: compact version, auto-update toggle,
/// manual Check now, and inline support/legal links. Replaces the old 7-row card.
/// Every link opens a page in the browser or a file on this Mac; nothing is sent automatically.
struct NotchSettingsAbout: View {
    @ObservedObject private var updates = UpdateController.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) {
                    versionAndUpdates
                    Spacer(minLength: 8)
                    links
                }
                VStack(alignment: .leading, spacing: 6) {
                    versionAndUpdates
                    links
                }
            }
            if let note = updates.lastStatusNote {
                Text(note)
                    .font(.harbor(.caption))
                    .foregroundStyle(Theme.textMuted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 4)
        .padding(.top, 2)
    }

    private var versionAndUpdates: some View {
        HStack(spacing: 6) {
            Text("Harbor \(Self.versionLine())")
                .font(.harbor(.footnote, weight: .medium))
                .foregroundStyle(Theme.textSecondary)
                .help("The version and build of this copy of Harbor.")
            Text("·").font(.harbor(.footnote)).foregroundStyle(Theme.textMuted).accessibilityHidden(true)
            Button { updates.automaticallyChecksForUpdates.toggle() } label: {
                Text("Auto-update: \(updates.automaticallyChecksForUpdates ? "On" : "Off")")
                    .font(.harbor(.footnote))
                    .foregroundStyle(Theme.textMuted)
            }
            .buttonStyle(.plain)
            .help("Checks for signed Harbor updates automatically without sending system profiling telemetry.")
            Text("·").font(.harbor(.footnote)).foregroundStyle(Theme.textMuted).accessibilityHidden(true)
            Button { updates.checkForUpdates() } label: {
                Text("Check now")
                    .font(.harbor(.footnote, weight: .medium))
                    .foregroundStyle(Theme.textSecondary)
            }
            .buttonStyle(.plain)
            .accessibilityLabel("Check for Updates")
        }
        .fixedSize(horizontal: true, vertical: false)
    }

    private var links: some View {
        HStack(spacing: 8) {
            footerLink("Help", hint: "Opens Harbor's support page in your browser") {
                Self.open(HarborLinks.support)
            }
            footerLink("File GitHub issue", hint: "Opens a new GitHub issue in your browser") {
                Self.open(HarborLinks.reportIssue)
            }
            footerLink("Privacy", hint: "Opens Harbor's privacy policy in your browser") {
                Self.open(HarborLinks.privacyPolicy)
            }
            footerLink("Terms", hint: "Opens Harbor's terms of use in your browser") {
                Self.open(HarborLinks.terms)
            }
            footerLink("Licenses", hint: "Opens the third-party notices") {
                Self.openAcknowledgements()
            }
        }
        .fixedSize(horizontal: true, vertical: false)
    }

    private func footerLink(_ title: String, hint: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.harbor(.footnote))
                .foregroundStyle(Theme.textMuted)
        }
        .buttonStyle(.plain)
        .help(hint)
        .accessibilityLabel(title)
        .accessibilityHint(hint)
    }

    // MARK: Version and notices

    /// "0.1.10 (169)", read from the app's own Info.plist; "Unknown" for a field it lacks.
    static func versionLine(_ info: [String: Any]? = Bundle.main.infoDictionary) -> String {
        let version = (info?["CFBundleShortVersionString"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let build = (info?["CFBundleVersion"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        switch (version, build) {
        case let (version?, build?): return "\(version) (\(build))"
        case let (version?, nil): return version
        case let (nil, build?): return "Build \(build)"
        case (nil, nil): return "Unknown"
        }
    }

    /// The notices bundled with the app, when this copy has them.
    static func bundledNotices(_ bundle: Bundle = .main) -> URL? {
        guard let url = bundle.resourceURL?.appendingPathComponent("Licenses/THIRD_PARTY_NOTICES.md"),
              FileManager.default.isReadableFile(atPath: url.path) else { return nil }
        return url
    }

    /// Opens a page in the browser. The panel steps aside first (Permissions.stepAside),
    /// as it does for System Settings, so the page isn't left under it.
    static func open(_ url: URL) {
        Permissions.stepAside()
        NSWorkspace.shared.open(url)
    }

    /// The bundled notices in TextEdit, which every Mac has; the published page otherwise.
    static func openAcknowledgements() {
        Permissions.stepAside()
        let textEdit = URL(fileURLWithPath: "/System/Applications/TextEdit.app")
        guard let notices = bundledNotices(), FileManager.default.fileExists(atPath: textEdit.path) else {
            NSWorkspace.shared.open(HarborLinks.acknowledgements)
            return
        }
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.activates = true
        NSWorkspace.shared.open([notices], withApplicationAt: textEdit, configuration: configuration) { _, error in
            guard error != nil else { return }
            DispatchQueue.main.async { NSWorkspace.shared.open(HarborLinks.acknowledgements) }
        }
    }
}

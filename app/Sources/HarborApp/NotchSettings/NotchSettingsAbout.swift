import AppKit
import SwiftUI

/// Settings › General › About Harbor: the version and build this copy is, and the
/// ways to get help, report a problem, and read the privacy policy, the terms and
/// the third-party notices. Every row opens a page in the browser or a file on this
/// Mac; nothing is sent from Harbor when one is pressed.
struct NotchSettingsAbout: View {
    @ObservedObject private var updates = UpdateController.shared

    var body: some View {
        NotchSettingsChrome.card {
            versionRow
            NotchSettingsChrome.hairline
            updatesRow
            if let note = updates.lastStatusNote {
                NotchSettingsChrome.note(note, tone: .plain)
            }
            NotchSettingsChrome.hairline
            linkRow("Get help", detail: "Questions, known problems and how to reach the people who make Harbor.",
                    pill: "Open", hint: "Opens Harbor's support page in your browser") {
                Self.open(HarborLinks.support)
            }
            NotchSettingsChrome.hairline
            linkRow("Report a problem",
                    detail: "Opens a new issue on GitHub in your browser. Nothing is sent from Harbor: "
                        + "you choose what to write and attach.",
                    pill: "Open", hint: "Opens a new GitHub issue in your browser") {
                Self.open(HarborLinks.reportIssue)
            }
            NotchSettingsChrome.hairline
            linkRow("Privacy policy", detail: "What Harbor keeps, what can leave this Mac, and how to delete it.",
                    pill: "Open", hint: "Opens Harbor's privacy policy in your browser") {
                Self.open(HarborLinks.privacyPolicy)
            }
            NotchSettingsChrome.hairline
            linkRow("Terms", detail: "The terms for using Harbor.",
                    pill: "Open", hint: "Opens Harbor's terms of use in your browser") {
                Self.open(HarborLinks.terms)
            }
            NotchSettingsChrome.hairline
            linkRow("Acknowledgements", detail: "The open-source software in Harbor and its licences.",
                    pill: "Open", hint: "Opens the third-party notices") {
                Self.openAcknowledgements()
            }
        }
    }

    // MARK: Rows

    private var versionRow: some View {
        NotchSettingsRow("Version", help: "The version and build of this copy of Harbor.") {
            Text(Self.versionLine())
        } control: {
            EmptyView()
        }
        .accessibilityElement(children: .combine)
    }

    private var updatesRow: some View {
        NotchSettingsRow("Automatic updates",
                         help: "Checks for EdDSA-signed Harbor updates automatically without sending system profiling telemetry.",
                         detailLines: nil) {
            Text(updates.automaticallyChecksForUpdates
                 ? "Checks automatically · signed updates only"
                 : "Off · check manually when you want")
        } control: {
            HStack(spacing: 8) {
                NotchSettingsChrome.pill("Check now") {
                    updates.checkForUpdates()
                }
                .accessibilityLabel("Check for Updates")
                .accessibilityHint("Checks for a newer signed version of Harbor")
                Toggle("Check for updates automatically", isOn: $updates.automaticallyChecksForUpdates)
                    .toggleStyle(NotchSwitch())
            }
        }
    }

    private func linkRow(_ title: String, detail: String, pill: String, hint: String,
                         action: @escaping () -> Void) -> some View {
        NotchSettingsRow(title, help: detail, detailLines: nil) {
            Text(detail)
        } control: {
            NotchSettingsChrome.pill(pill, action: action)
                .accessibilityLabel(title)
                .accessibilityHint(hint)
        }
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

import AppKit
import SwiftUI

/// Settings ▸ Privacy ▸ Use apps for me: lets Harbor press buttons, type and pick menu
/// items in the app in front when the person asks (docs/plans/2026-12-18-app-control.md).
/// Off until they turn it on. The service holds the switch; the native side reads one
/// default (HarborClient.appControlDefaultsKey), kept in step with what the service
/// confirmed: turning off clears it first, so a failed request never leaves it on.
struct NotchSettingsAppControl: View {
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    /// What the service last confirmed; the state kept since the last read this launch
    /// is in the first frame, so the card does not grow when the read lands.
    @State private var state: AppControlSettings?
    @State private var busy = false
    @State private var checking = false
    @State private var message: String?
    @State private var accessGranted: Bool

    static let title = "Use apps for me"
    static let summary = "Ask Harbor to click, type and pick menu items in the app in front."
    static let expectations = [
        "Harbor asks before it sends, deletes, pays or submits anything.",
        "It never touches passwords, sign-in windows or security settings.",
        "It asks the first time it uses each app.",
    ]
    static let appsLine = "Apps Harbor may use without asking first:"
    static let failureLine = "Couldn't save that. Try again in a moment."

    @MainActor
    init(refreshes: Bool) {
        self.refreshes = refreshes
        _state = State(initialValue: refreshes ? Self.kept : nil)
        _accessGranted = State(initialValue: refreshes ? AXIsProcessTrusted() : true)
    }

    /// The state as last confirmed, in memory for the app's lifetime only.
    @MainActor private static var kept: AppControlSettings?
    /// Bumped by every change made here: a read that started before one is older and
    /// must neither replace the state nor write the default.
    @MainActor private static var generation = 0

    /// Reads the state once at app start (SettingsLoader.warmUp) and puts the native
    /// default in step with it.
    @MainActor static func warmUp() async {
        let started = generation
        guard let read = await HarborClient().appControlState() else { return }
        guard started == generation else { return }
        HarborClient.syncAppControlDefault(read.enabled)
        kept = read
    }

    var body: some View {
        Group {
            if let shown = state {
                rows(shown)
            } else {
                NotchSettingsRow(Self.title, help: Self.summary) {
                    Text(checking ? "Checking…" : "Not confirmed · check again")
                } control: {
                    NotchSettingsChrome.pill("Check") { Task { await refresh() } }
                        .disabled(checking)
                }
                note
            }
        }
        .task {
            guard refreshes else { return }
            await refresh()
        }
        .task {
            // Accessibility can be switched on in System Settings while this is showing.
            guard refreshes else { return }
            while !Task.isCancelled {
                accessGranted = AXIsProcessTrusted()
                try? await Task.sleep(nanoseconds: 2_000_000_000)
            }
        }
    }

    @ViewBuilder private var note: some View {
        if let message {
            NotchSettingsChrome.note(message, tone: .bad)
        }
    }

    @ViewBuilder private func rows(_ shown: AppControlSettings) -> some View {
        NotchSettingsRow(Self.title, help: Self.summary, detailLines: nil) {
            Text(Self.summary)
        } control: {
            Toggle(Self.title, isOn: Binding(get: { shown.enabled }, set: { set($0) }))
                .toggleStyle(NotchSwitch())
                .disabled(busy)
        }
        note
        if shown.enabled {
            if !accessGranted {
                NotchSettingsChrome.hairline
                let note = PrivacyNames.protectionOverride != nil
                    ? "Allow Harbor in \(PrivacyNames.accessibilityPath) — you can choose specific apps or allow all apps."
                    : "Harbor can't use apps until it's switched on in \(PrivacyNames.accessibilityPath)."
                NotchSettingsRow(PrivacyNames.protectionOverride != nil ? PrivacyNames.accessibility : "Needs \(PrivacyNames.accessibility)",
                                 help: "Allow Harbor in \(PrivacyNames.accessibilityPath).",
                                 detailLines: nil) {
                    Text(note)
                } control: {
                    NotchSettingsChrome.pill("Allow…", primary: true) {
                        Permissions.requestAccessibility()
                        accessGranted = AXIsProcessTrusted()
                    }
                    .accessibilityLabel("Allow \(PrivacyNames.accessibility) for Harbor")
                }
            }
            NotchSettingsChrome.hairline
            VStack(alignment: .leading, spacing: 4) {
                ForEach(Self.expectations, id: \.self) { line in
                    Text(line).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 10)
            if !shown.apps.isEmpty {
                NotchSettingsChrome.hairline
                NotchSettingsRow(Self.appsLine, help: "Apps you chose Always allow for.", detailLines: nil) {
                    Text(shown.apps.map(\.name).joined(separator: ", "))
                } control: {
                    NotchSettingsChrome.pill("Forget these") { forget() }
                        .disabled(busy)
                        .accessibilityLabel("Forget the apps Harbor may use without asking first")
                }
            }
        }
    }

    private func refresh() async {
        checking = true
        let started = Self.generation
        let read = await HarborClient().appControlState()
        checking = false
        guard !busy, started == Self.generation else { return }
        if let read {
            adopt(read)
            message = nil
        }
    }

    /// The service confirmed this: show it, keep it, and put the native default in step.
    private func adopt(_ confirmed: AppControlSettings) {
        state = confirmed
        guard refreshes else { return }
        HarborClient.syncAppControlDefault(confirmed.enabled)
        Self.kept = confirmed
    }

    /// Turning off clears the native default first. A failed request leaves the card where
    /// it was and the default as it was (off after a turn-off, unchanged after a turn-on).
    private func set(_ on: Bool) {
        guard refreshes, !busy else { return }
        busy = true
        message = nil
        Self.generation &+= 1
        if !on { HarborClient.syncAppControlDefault(false) }
        Task {
            if let confirmed = await HarborClient().setAppControl(enabled: on) {
                adopt(confirmed)
            } else {
                message = Self.failureLine
            }
            busy = false
        }
    }

    private func forget() {
        guard refreshes, !busy else { return }
        busy = true
        message = nil
        Self.generation &+= 1
        Task {
            if let confirmed = await HarborClient().forgetAppControlApps() {
                adopt(confirmed)
            } else {
                message = Self.failureLine
            }
            busy = false
        }
    }
}

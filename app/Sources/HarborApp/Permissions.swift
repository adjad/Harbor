import AppKit
import EventKit
import UserNotifications
import CoreGraphics
import ApplicationServices
import Contacts

// Every macOS privacy prompt Harbor can cause, and when. The rule: Harbor never
// asks on its own. A prompt only ever follows the person's click on a button
// that says what it is for.
//
//   - Calendar, Reminders, Mail and Notes (Automation), Contacts and
//     Notifications: their rows in the setup window's Permissions step and on
//     the notch's permission page (FirstRunPermissions.request), one click per
//     row. A Brief, Day or Ask row about a source Harbor can't read opens that page
//     (`openFix`, NotchPermissionPage). The window's step stays for setup,
//     Settings › Privacy's Permissions… and the menu bar.
//   - The readers never ask: Calendar and Reminders report "not allowed yet"
//     (RemindersWriter.Access.passive), Contacts is started with mayAsk false,
//     and Mail and Notes skip their scripted reads until Automation has an
//     answer (they read the on-disk copy instead, with Full Disk Access).
//   - Screen Recording and Accessibility: Settings › Privacy's More Access… or
//     Smart Search's own button, one surface per click.
//   - Full Disk Access has no prompt: its Settings page opens instead.
//
// Harbor never asks for what it doesn't use: Camera, Photos, Location, Input
// Monitoring (the hotkeys use Carbon, which needs none).
extension Notification.Name {
    /// Opens the setup window on its Permissions step.
    static let harborOpenPermissions = Notification.Name("HarborOpenPermissions")
    /// Opens the notch on its permission page, on the Item rawValue in `object`
    /// (the whole list when nil).
    static let harborOpenPermissionPage = Notification.Name("HarborOpenPermissionPage")
    /// Something macOS shows is about to open: the notch panel, which sits above
    /// normal windows, tucks away so it can't open underneath.
    static let harborStepAside = Notification.Name("HarborStepAside")
    /// What the panel tucked away for has been answered: it can come back.
    static let harborStepBack = Notification.Name("HarborStepBack")
    /// Asks for the next extra that is still off (Settings › Privacy's More Access…).
    static let harborGrantMoreAccess = Notification.Name("HarborGrantMoreAccess")
    /// Opens settings in the notch, on the Google section
    /// (the Brief's Gmail reconnect link, BriefFix.open).
    static let harborOpenSettings = Notification.Name("HarborOpenSettings")
}

enum Permissions {
    /// Before anything macOS shows on its own: a question, a System Settings page.
    static func stepAside() { NotificationCenter.default.post(name: .harborStepAside, object: nil) }

    /// After the question it stepped aside for has an answer.
    static func stepBack() { NotificationCenter.default.post(name: .harborStepBack, object: nil) }

    /// A Brief, Day or Ask fix link. A permission opens its page in the notch,
    /// which says what it is for and where it stands before anything else opens.
    /// Any other System Settings page (Internet Accounts) opens directly.
    static func openFix(_ url: URL) {
        if let item = NotchPermissionPage.item(forFix: url.absoluteString) {
            // Calendar and Reminders that macOS hasn't answered ask right away, so the
            // person doesn't click Allow twice (AppDelegate presses the page's row).
            let ask = asksDirectly(item, status: eventKitStatus(item))
            NotificationCenter.default.post(name: .harborOpenPermissionPage, object: item.rawValue,
                                            userInfo: ask ? ["ask": true] : nil)
        } else {
            if url.scheme == "x-apple.systempreferences" { PrivacyRelaunch.notePaneOpened() }
            stepAside()
            NSWorkspace.shared.open(url)
        }
    }

    /// The link's words: a permission's link opens Harbor's own page, not the
    /// System Settings page its label names.
    static func fixLabel(_ action: BriefDetail.Action) -> String {
        NotchPermissionPage.item(forFix: action.url) == nil ? action.label : allowLabel
    }

    static let allowLabel = "Allow…"

    // MARK: Ask's fix buttons

    /// System Settings > Privacy & Security > Contacts.
    static let contactsAccess = BriefDetail.Action(
        label: "Open Contacts settings ↗",
        url: "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_Contacts")

    /// The buttons under an Ask reply whose tools weren't allowed to read a
    /// source (`needs_access` kinds, AskAccess), as things stand now: a fix
    /// macOS already reports done is dropped. Contacts is independent of Full
    /// Disk Access (useful for emails/lookups and for users who grant per-folder
    /// access on macOS 27.4+), so it always offers its own Contacts fix.
    /// Status reads only: it never asks.
    @MainActor static func askFixes(_ kinds: [String]) -> [BriefDetail.Action] {
        return askFixes(kinds.filter { !askFixDone($0) }, contactsWaitForFullDiskAccess: false)
    }

    /// The Brief and Day's own link for each kind, plus Contacts, each link once. Pure.
    static func askFixes(_ kinds: [String], contactsWaitForFullDiskAccess: Bool) -> [BriefDetail.Action] {
        var out: [BriefDetail.Action] = []
        for kind in kinds {
            let kind = kind == "contacts_access" && contactsWaitForFullDiskAccess ? "full_disk_access" : kind
            guard let fix = kind == "contacts_access" ? contactsAccess : SourceAccess.fix(for: kind),
                  !out.contains(where: { $0.url == fix.url }) else { continue }
            out.append(fix)
        }
        return out
    }

    /// macOS now says yes, so the reply's old button would do nothing.
    private static func askFixDone(_ kind: String) -> Bool {
        switch kind {
        case "calendar_access": return RemindersWriter.Access.isReadable(.event)
        case "reminders_access": return RemindersWriter.Access.isReadable(.reminder)
        case "contacts_access": return CNContactStore.authorizationStatus(for: .contacts) == .authorized
        default: return false
        }
    }

    /// What a Mail or Notes read says when its on-disk copy failed. When the app
    /// is open but Automation was never decided, Harbor skipped reading it through
    /// the app (asking would prompt), so "open Mail" would be wrong: the reason
    /// points at the Mail & Notes row instead, and its Brief link (Automation's
    /// kind) opens that row through openFix. Pure.
    static func unaskedAutomation(app: String, appRunning: Bool, automationDecided: Bool,
                                  failure: (kind: String, reason: String)) -> (kind: String, reason: String) {
        guard appRunning, !automationDecided else { return failure }
        return ("mail_automation", "\(app) is open, but Harbor hasn't been allowed to read it yet. Open Harbor's "
                + "Settings, choose Review next to Mac permissions under Privacy, and click Allow next to Mail & Notes.")
    }

    // MARK: Grant More Access

    /// The access Harbor can use beyond the setup window's rows, each asked for on its own.
    enum Extra: CaseIterable, Equatable {
        case screenRecording, accessibility, fullDiskAccess

        var title: String {
            switch self {
            case .screenRecording: return "Screen Recording"
            case .accessibility: return PrivacyNames.accessibility
            case .fullDiskAccess: return PrivacyNames.fullDiskAccess
            }
        }

        var reason: String {
            switch self {
            case .screenRecording: return "so Harbor can look at your screen when you ask about it"
            case .accessibility: return "so Harbor can read the window you're asking about"
            case .fullDiskAccess: return "so Harbor can read Messages, Mail and Notes when those apps are closed, and your files"
            }
        }
    }

    /// What is still off, in the order More Access… offers it. Pure.
    static func missing(screenRecording: Bool, accessibility: Bool, fullDiskAccess: Bool) -> [Extra] {
        Extra.allCases.filter {
            switch $0 {
            case .screenRecording: return !screenRecording
            case .accessibility: return !accessibility
            case .fullDiskAccess: return !fullDiskAccess
            }
        }
    }

    static func missingExtras() -> [Extra] {
        missing(screenRecording: CGPreflightScreenCaptureAccess(), accessibility: AXIsProcessTrusted(),
                fullDiskAccess: hasFullDiskAccess())
    }

    /// One system surface for one extra: its prompt the first time, its Settings
    /// page after that (macOS shows each prompt only once), and nothing when it is
    /// already on.
    static func request(_ extra: Extra) {
        switch extra {
        case .screenRecording: requestScreenRecording()
        case .accessibility: requestAccessibility()
        case .fullDiskAccess: if !hasFullDiskAccess() { openFullDiskAccessPane() }
        }
    }

    enum Surface: Equatable { case none, prompt, settings }

    /// What one click shows for a promptable permission. Pure.
    static func surface(granted: Bool, promptedBefore: Bool) -> Surface {
        granted ? .none : (promptedBefore ? .settings : .prompt)
    }

    static let screenRecordingPromptedKey = "harbor.screenRecordingPrompted"
    static let accessibilityPromptedKey = "harbor.accessibilityPrompted"

    // A grant macOS shows as on but doesn't apply. Found 2026-11-11: System Settings
    // listed Harbor as on for Screen Recording and Accessibility while both checks said
    // no. macOS had saved each grant against the code hash of one build (its record
    // read `cdhash H"…"`, not Harbor's certificate), so a newer copy of Harbor doesn't
    // match it and the switch in System Settings is already on, with nothing to flip.
    // Calendar and Reminders are saved the same way (found 2026-11-22: the Brief kept
    // asking after both were switched on). The way out is to drop that record and ask
    // again, which binds it to this copy.

    /// macOS's name for the grant `tccutil` resets, and the marker that says Harbor
    /// already showed its one question (nil for Calendar and Reminders, which have
    /// no such marker: macOS's own status says whether it was asked). Nil for any
    /// other permission.
    static func staleGrant(_ item: FirstRunPermissions.Item) -> (service: String, promptedKey: String?)? {
        switch item {
        case .screenRecording: return ("ScreenCapture", screenRecordingPromptedKey)
        case .accessibility: return ("Accessibility", accessibilityPromptedKey)
        case .calendar: return ("Calendar", nil)
        case .reminders: return ("Reminders", nil)
        default: return nil
        }
    }

    /// `tccutil reset <service> <bundle>`, only ever for Harbor's own bundle id; nil
    /// for an unbundled developer build, so it never runs there. Pure.
    static func startOverArguments(_ item: FirstRunPermissions.Item, bundleID: String?) -> [String]? {
        guard let grant = staleGrant(item), let bundleID, bundleID == HarborReset.bundleID else { return nil }
        return ["reset", grant.service, bundleID]
    }

    /// Forget one saved answer so macOS asks again for this copy of Harbor. Only from
    /// the person's own press. True when macOS dropped it; the next press of Allow
    /// shows macOS's question.
    @discardableResult
    static func startOver(_ item: FirstRunPermissions.Item) -> Bool {
        guard let grant = staleGrant(item),
              let arguments = startOverArguments(item, bundleID: Bundle.main.bundleIdentifier) else { return false }
        let tcc = Process()
        tcc.executableURL = URL(fileURLWithPath: HarborReset.tccutil)
        tcc.arguments = arguments
        tcc.standardOutput = FileHandle.nullDevice
        tcc.standardError = FileHandle.nullDevice
        guard (try? tcc.run()) != nil else { return false }
        tcc.waitUntilExit()
        guard tcc.terminationStatus == 0 else { return false }
        if let key = grant.promptedKey { UserDefaults.standard.removeObject(forKey: key) }
        return true
    }

    /// Whether a Brief or Day row's Allow… asks macOS's own question straight away: only
    /// Calendar and Reminders while macOS has no answer yet. Pure; status reads never ask.
    static func asksDirectly(_ item: FirstRunPermissions.Item, status: EKAuthorizationStatus) -> Bool {
        (item == .calendar || item == .reminders) && status == .notDetermined
    }

    /// The status the Brief row's Allow… decides on, read without asking.
    private static func eventKitStatus(_ item: FirstRunPermissions.Item) -> EKAuthorizationStatus {
        EKEventStore.authorizationStatus(for: item == .reminders ? .reminder : .event)
    }

    // Screen Recording: needed for screen_capture (the `screencapture` CLI wrapper).
    static func requestScreenRecording() {
        let defaults = UserDefaults.standard
        switch surface(granted: CGPreflightScreenCaptureAccess(),
                       promptedBefore: defaults.bool(forKey: screenRecordingPromptedKey)) {
        case .none: break
        case .prompt:
            defaults.set(true, forKey: screenRecordingPromptedKey)
            PrivacyRelaunch.notePaneOpened()
            stepAside()
            CGRequestScreenCaptureAccess()
        case .settings:
            openSettingsPane("com.apple.settings.PrivacySecurity.extension?Privacy_ScreenCapture")
        }
    }

    // Accessibility: UI automation and page reading. The first time, the system
    // prompt (it has its own Open System Settings button); after that, the page.
    // Never both at once.
    static func requestAccessibility() {
        let defaults = UserDefaults.standard
        switch surface(granted: AXIsProcessTrusted(),
                       promptedBefore: defaults.bool(forKey: accessibilityPromptedKey)) {
        case .none: break
        case .prompt:
            defaults.set(true, forKey: accessibilityPromptedKey)
            PrivacyRelaunch.notePaneOpened()
            stepAside()
            let axOpts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(axOpts)
        case .settings:
            openSettingsPane(PrivacyNames.accessibilityPane)
        }
    }

    /// Whether Harbor has Accessibility / System & App Protection Override access
    /// globally or (on macOS 27.3+) specifically for `pid` via Choose Apps.
    /// Checking `AXIsProcessTrusted()` alone returns `false` when the user chose
    /// per-app access in System & App Protection Override.
    static func hasAccessibilityAccess(for pid: pid_t? = nil) -> Bool {
        if AXIsProcessTrusted() { return true }
        guard PrivacyNames.protectionOverride != nil, let pid, pid > 0 else { return false }
        let axApp = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(axApp, 0.35)
        var role: CFTypeRef?
        return AXUIElementCopyAttributeValue(axApp, kAXRoleAttribute as CFString, &role) == .success
    }

    // Not promptable: the user must grant access in System Settings. On macOS 27.4+
    // this opens Privacy & Security › Files & Folders (where individual folders like
    // ~/Library/Messages can be granted without Full Disk Access); earlier versions
    // open Full Disk Access directly.
    static var fullDiskAccessPane: String { PrivacyNames.fullDiskAccessPane }

    /// Whether Full Disk Access (or access to every existing Apple store) is on:
    /// the system's own privacy database opens only with Full Disk Access, and all
    /// existing Mail/Messages/Notes stores reading (`.on`, not `.partial`) also proves it.
    static func hasFullDiskAccess() -> Bool {
        let fd = open("/Library/Application Support/com.apple.TCC/TCC.db", O_RDONLY)
        if fd >= 0 { close(fd); return true }
        return AccessProbe.probe().state == .on
    }

    static func openFullDiskAccessPane() {
        openSettingsPane(fullDiskAccessPane)
    }

    /// Rewrites `Privacy_AllFiles` to `Privacy_FilesAndFolders` on macOS 27.4+, where
    /// macOS drops `Privacy_AllFiles` deep links back to top-level Privacy & Security. Pure.
    static func normalizedSettingsPane(_ path: String, usesFilesAndFolders: Bool = PrivacyNames.usesFilesAndFolders) -> String {
        guard usesFilesAndFolders, path.hasSuffix("?Privacy_AllFiles") else { return path }
        return String(path.dropLast("Privacy_AllFiles".count)) + "Privacy_FilesAndFolders"
    }

    /// Every privacy page Harbor opens. Switching Harbor on there can make macOS
    /// offer Quit & Reopen, so Harbor notes it first (PrivacyRelaunch).
    /// On macOS 27.4+, opening Files & Folders also brings up the floating
    /// ProtectedFolderHelper beside System Settings so users can drag Messages, Mail
    /// or Notes straight into Harbor's `+` picker (or reveal them in Finder) without
    /// manually hunting in hidden `~/Library` folders.
    static func openSettingsPane(_ path: String) {
        let resolved = normalizedSettingsPane(path)
        if let url = URL(string: "x-apple.systempreferences:\(resolved)") {
            PrivacyRelaunch.notePaneOpened(fullDiskAccess: PrivacyRelaunch.isFullDiskAccessPane(path))
            stepAside()
            if !NSWorkspace.shared.open(url) { openFallback(for: path) }
            if PrivacyRelaunch.isFullDiskAccessPane(path) && PrivacyNames.usesFilesAndFolders {
                Task { @MainActor in
                    ProtectedFolderHelperController.shared.showIfNeeded()
                }
            }
        }
    }

    /// Opens a System Settings pane without spawning a second copy of the folder helper
    /// (used by the folder helper itself and buttons that already opened it with custom targets).
    static func openSettingsPaneOnly(_ path: String) {
        let resolved = normalizedSettingsPane(path)
        if let url = URL(string: "x-apple.systempreferences:\(resolved)") {
            PrivacyRelaunch.notePaneOpened(fullDiskAccess: PrivacyRelaunch.isFullDiskAccessPane(path))
            stepAside()
            if !NSWorkspace.shared.open(url) { openFallback(for: path) }
        }
    }

    /// The page to open when a deep link didn't (a macOS that renamed its anchor):
    /// Privacy & Security itself, or for Harbor's Notifications entry the Notifications
    /// page. The person is never left with a button that did nothing. Pure.
    static func fallbackPane(for path: String) -> String {
        path.hasPrefix("com.apple.Notifications-Settings.extension") ? "com.apple.Notifications-Settings.extension"
            : "com.apple.settings.PrivacySecurity.extension"
    }

    static func openFallback(for path: String) {
        NSLog("Harbor: System Settings didn't open \(path); opening \(fallbackPane(for: path))")
        if let url = URL(string: "x-apple.systempreferences:" + fallbackPane(for: path)) { NSWorkspace.shared.open(url) }
    }
}

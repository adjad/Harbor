#if HARBOR_NOTCH_QA
import AppKit
import SwiftUI

// The onboarding window's steps, rendered to PNG for review, plus its two
// drawings in light and dark. Every request is refused in-process (the same
// Refuse protocol as the setup card's scenes), Getting to know you starts
// already loaded, and the Google step shows a fixture without asking the
// service. Permission rows show what macOS says about this QA binary.
//
//   swift build -Xswiftc -DHARBOR_NOTCH_QA
//   HARBOR_NOTCH_QA_ONBOARDING=1 HARBOR_QA_OFFSCREEN=1 HARBOR_NOTCH_QA_OUT=/some/dir .build/debug/HarborApp
@MainActor
enum NotchQAOnboarding {
    private static var windows: [(String, NSWindow)] = []
    /// Where the blocked Meet row sits, in points from the top of the You window.
    private static let blockedRowFromTop: CGFloat = 972

    static func run(outDir: URL, offscreen: Bool) {
        URLProtocol.registerClass(NotchQASetup.Refuse.self)
        let app = NSApplication.shared
        app.setActivationPolicy(offscreen ? .accessory : .regular)

        let downloading = NotchQASetup.model(NotchQASetup.status(), downloads: [
            NotchQASetup.task("downloading", done: 2.4e9, speed: 18e6)])
        let ready = NotchQASetup.model(NotchQASetup.status(ready: true, installed: true))
        let ownOmlxUnavailable = NotchQASetup.model(NotchQASetup.status(ready: false, bundled: false, installed: false))
        let sampleOllama = SetupStatus.Engine(
            id: "ollama", label: "Ollama", port: 11434, runsTools: true,
            summary: "Ollama on this Mac", howToStart: "ollama serve", url: "https://ollama.com",
            running: true, models: 1, modelIds: ["qwen2.5:14b"]
        )

        func knowYou() -> KnowYouModel {
            let model = KnowYouModel(client: HarborClient(deliverySession: refusing()))
            model.profile.name = "Sam"
            model.loaded = true
            return model
        }
        func google(_ accounts: [[String: Any]], message: String = "", authorizing: Bool = false) -> GoogleAccountModel {
            let model = GoogleAccountModel()
            model.status = GoogleStatus.parse(["accounts": accounts, "client_source": "builtin"])
            model.loaded = true
            model.message = message
            model.authorizing = authorizing
            return model
        }
        let sam: [String: Any] = [
            "email": "sam@example.com", "state": "connected", "message": "Connected", "calendar": true,
            "workspace": true, "workspace_requested": true,
            "workspace_declined": ["https://www.googleapis.com/auth/drive.readonly",
                                   "https://www.googleapis.com/auth/chat.spaces.readonly"],
        ]
        let gmailMissing = "Harbor could not connect Gmail: Gmail read access wasn't granted — on Google's consent screen, "
            + "tick the box to view your email messages, then try again"

        let scenes: [(String, OnboardingStep, SetupGuideModel, GoogleAccountModel, CGFloat)] = [
            ("1-model", .brain, downloading, google([]), 600),
            ("2-permissions", .permissions, downloading, google([]), 640),
            ("3-google", .google, downloading, google([]), 600),
            ("3-google-waiting", .google, downloading, google([], authorizing: true), 600),
            ("3-google-connected", .google, downloading, google([sam]), 640),
            ("3-google-gmail-missing", .google, downloading, google([], message: gmailMissing), 600),
            ("4-about-you", .knowYou, downloading, google([]), 600),
            ("5-how-to-use", .tour, ready, google([sam]), 1260),
        ]
        // The You step's scenes are drawn one at a time below: the step reads what
        // is chosen when it appears, so each scene sets that first.
        // Tall windows, so the step's whole scroll content is in the image.
        let youScenes: [(String, () -> Void, Bool, CGFloat)] = [
            ("you-personas", { choose(nil) }, false, 940),
            ("you-builder-subtypes", { choose(.builderUI) }, false, 1240),
            ("you-change-list", { choose(.builderLearn) }, true, 1240),
            ("you-change-list-blocked", {
                choose(.builderLearn)
                _ = WildcardTabs.set([.study, .ideate])
            }, true, 1240),
        ]
        // Every step at the size the window really opens at on a 13-inch MacBook Air
        // with the Dock showing (about 840 pt under the menu bar), so a review sees
        // what fits without scrolling. HARBOR_NOTCH_QA_ROOM picks another screen.
        let room = ProcessInfo.processInfo.environment["HARBOR_NOTCH_QA_ROOM"].flatMap(Double.init).map { CGFloat($0) } ?? 840
        let windowHeight = FirstRunSetup.windowHeight(room: room)
        // A new Mac: nothing asked yet. Then the same with Calendar and Full Disk Access allowed.
        let fresh: [FirstRunPermissions.Item: FirstRunPermissions.State] = [
            .calendar: .notAsked, .reminders: .notAsked, .contacts: .notAsked, .fullDiskAccess: .notAsked,
            .mail: .notAsked, .messages: .notAsked, .notifications: .notAsked, .screenRecording: .notAsked,
            .accessibility: .notAsked]
        var granted = fresh
        granted[.calendar] = .allowed
        granted[.contacts] = .allowed
        granted[.fullDiskAccess] = .allowed
        let windowScenes: [(String, OnboardingStep, [FirstRunPermissions.Item: FirstRunPermissions.State])] =
            OnboardingStep.allCases.map { ("\($0.rawValue + 1)-\($0)", $0, fresh) }
        // Keep the shared probe at all-refused for the fresh scenes so Step 3 shows
        // "Skip for now" (no Mail yet) and Step 7 shows the macOS 27.4 setup diagram.
        AccessProbeMonitor.shared.qaShowReading(
            AccessProbe.Reading(outcomes: [.messages: .refused, .mail: .refused, .notes: .refused]),
            probed: true)
        for (name, step, states) in windowScenes {
            let setup = step == .brain || step == .permissions ? downloading : ready
            var view = FirstRunSetupView(setup: setup, knowYou: knowYou(), google: google([]), initialStep: step,
                                         openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
            view.qaPermissionStates = states
            add("onboarding-window-\(name)", AnyView(view.frame(height: windowHeight)),
                size: CGSize(width: FirstRunSetup.width, height: windowHeight), scheme: .dark, offscreen: offscreen)
        }
        // Step 1 with user's own external oMLX missing a Harbor model: 1-click switch to built-in engine.
        var ownOmlxView = FirstRunSetupView(setup: ownOmlxUnavailable, knowYou: knowYou(), google: google([]),
                                            initialStep: .brain, openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
        ownOmlxView.qaPermissionStates = fresh
        ownOmlxView.qaStillLookingOverride = false
        add("onboarding-window-1-own-omlx", AnyView(ownOmlxView.frame(height: windowHeight)),
            size: CGSize(width: FirstRunSetup.width, height: windowHeight), scheme: .dark, offscreen: offscreen)
        // The first minute (item 5A): step 1 with the pill and Skip, Your apps with the Brief
        // already up while the model downloads, and the Skip sheet's two pages.
        var briefGranted = fresh
        briefGranted[.calendar] = .allowed
        briefGranted[.reminders] = .allowed
        briefGranted[.fullDiskAccess] = .allowed
        for (name, step, height) in [("first-minute-1-model", OnboardingStep.brain, windowHeight),
                                     ("first-minute-2-brief", .permissions, windowHeight),
                                     ("first-minute-2-brief-full", .permissions, CGFloat(1240))] {
            var view = FirstRunSetupView(setup: downloading, knowYou: knowYou(), google: google([]), initialStep: step,
                                         openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
            view.qaPermissionStates = step == .brain ? fresh : briefGranted
            if step == .permissions { view.qaBrief = firstMinuteBrief }
            add("onboarding-\(name)", AnyView(view.frame(height: height)),
                size: CGSize(width: FirstRunSetup.width, height: height), scheme: .dark, offscreen: offscreen)
        }
        for choice in OnboardingSkipDownload.Choice.allCases {
            let sheet = OnboardingSkipDownloadSheet(choice: choice, refreshes: false,
                                                    detectedEngines: [sampleOllama],
                                                    openDetailedSetup: {}, done: {})
            add("onboarding-first-minute-skip-\(choice.rawValue)", AnyView(sheet), size: CGSize(width: 600, height: 640),
                scheme: .dark, offscreen: offscreen)
        }
        for (name, step, setup, account, height) in scenes {
            let view = FirstRunSetupView(setup: setup, knowYou: knowYou(), google: account, initialStep: step,
                                         openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
                .frame(height: height)
            add("onboarding-\(name)", AnyView(view), size: CGSize(width: FirstRunSetup.width, height: height),
                scheme: .dark, offscreen: offscreen)
        }
        // The drawings on their own, in both appearances.
        for scheme in [ColorScheme.light, .dark] {
            let suffix = scheme == .light ? "light" : "dark"
            for style in [SurfaceLayout.Style.notch, .menuBar] {
                let drawing = VStack(alignment: .leading, spacing: 16) {
                    NotchLocationIllustration(style: style)
                    OpenNotchIllustration(tabs: FirstRunSetupView.tabLines)
                }
                .padding(24)
                .frame(width: 584)
                .background(scheme == .light ? Color(white: 0.96) : Color(white: 0.08))
                .environment(\.colorScheme, scheme)
                add("onboarding-drawings-\(style.rawValue)-\(suffix)", AnyView(drawing),
                    size: CGSize(width: 584, height: 330), scheme: scheme, offscreen: offscreen)
            }
        }
        if !offscreen { app.activate(ignoringOtherApps: true) }
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            for (name, window) in windows {
                guard let view = window.contentView else { continue }
                view.layoutSubtreeIfNeeded()
                guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { continue }
                view.cacheDisplay(in: view.bounds, to: rep)
                try? rep.representation(using: .png, properties: [:])?.write(to: outDir.appendingPathComponent("\(name).png"))
                print("\(name): \(Int(view.bounds.width))×\(Int(view.bounds.height)) pt")
            }
            // Full-access allowed scenes: shared probe is all-readable so 7-access-allowed shows
            // "You're all set" + 1-line confirmation and 2-permissions-some-allowed shows ✓ Allowed.
            AccessProbeMonitor.shared.qaShowReading(
                AccessProbe.Reading(outcomes: [.messages: .readable, .mail: .readable, .notes: .readable]),
                probed: true)
            for (scene, step) in [("2-permissions-some-allowed", OnboardingStep.permissions),
                                  ("7-access-allowed", OnboardingStep.access)] {
                var allowed = FirstRunSetupView(setup: step == .access ? ready : downloading, knowYou: knowYou(),
                                                google: google([]), initialStep: step, openDetailedSetup: {},
                                                finish: { _ in }, qaFixture: true)
                allowed.qaPermissionStates = granted
                add("onboarding-window-\(scene)", AnyView(allowed.frame(height: windowHeight)),
                    size: CGSize(width: FirstRunSetup.width, height: windowHeight), scheme: .dark, offscreen: offscreen)
                guard let (name, window) = windows.last else { continue }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if let view = window.contentView, let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.layoutSubtreeIfNeeded()
                    view.cacheDisplay(in: view.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?.write(to: outDir.appendingPathComponent("\(name).png"))
                    print("\(name): \(Int(view.bounds.width))×\(Int(view.bounds.height)) pt")
                }
            }
            // Partial Files & Folders scenes (Messages readable, Mail & Notes still off):
            // proves gold "1 of 3 · Mail, Notes still off" + "Add remaining" instead of misleading green ✓ Allowed.
            AccessProbeMonitor.shared.qaShowReading(
                AccessProbe.Reading(outcomes: [.messages: .readable, .mail: .refused, .notes: .refused]),
                probed: true)
            for (scene, step) in [("2-permissions-partial", OnboardingStep.permissions),
                                  ("7-access-partial", OnboardingStep.access)] {
                var partial = FirstRunSetupView(setup: step == .access ? ready : downloading, knowYou: knowYou(),
                                                google: google([]), initialStep: step, openDetailedSetup: {},
                                                finish: { _ in }, qaFixture: true)
                partial.qaPermissionStates = granted
                add("onboarding-window-\(scene)", AnyView(partial.frame(height: windowHeight)),
                    size: CGSize(width: FirstRunSetup.width, height: windowHeight), scheme: .dark, offscreen: offscreen)
                guard let (name, window) = windows.last else { continue }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                if let view = window.contentView, let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.layoutSubtreeIfNeeded()
                    view.cacheDisplay(in: view.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?.write(to: outDir.appendingPathComponent("\(name).png"))
                    print("\(name): \(Int(view.bounds.width))×\(Int(view.bounds.height)) pt")
                }
            }
            // The last step after a return from System Settings, with Full Disk Access still
            // not applied: the Reopen Harbor prompt (AccessProbeMonitor), drawn alone since
            // the prompt is shared.
            AccessProbeMonitor.shared.qaShowReading(
                AccessProbe.Reading(outcomes: [.messages: .refused, .mail: .refused, .notes: .refused]),
                probed: true)
            AccessProbeMonitor.shared.qaShowReopenPrompt(true)
            // Your apps offers it as well; "full" is that step at its tallest (Calendar allowed).
            var calendarOnly = fresh
            calendarOnly[.calendar] = .allowed
            let reopenScenes: [(String, OnboardingStep, [FirstRunPermissions.Item: FirstRunPermissions.State])] = [
                ("2-permissions-reopen", .permissions, fresh), ("2-permissions-reopen-full", .permissions, calendarOnly),
                ("7-access-reopen", .access, fresh)]
            for (scene, step, states) in reopenScenes {
                var reopen = FirstRunSetupView(setup: step == .access ? ready : downloading, knowYou: knowYou(), google: google([]),
                                               initialStep: step, openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
                reopen.qaPermissionStates = states
                add("onboarding-window-\(scene)", AnyView(reopen.frame(height: windowHeight)),
                    size: CGSize(width: FirstRunSetup.width, height: windowHeight), scheme: .dark, offscreen: offscreen)
                guard let (name, window) = windows.last else { continue }
                try? await Task.sleep(nanoseconds: 1_500_000_000)
                if let view = window.contentView, let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.layoutSubtreeIfNeeded()
                    view.cacheDisplay(in: view.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?.write(to: outDir.appendingPathComponent("\(name).png"))
                    print("\(name): \(Int(view.bounds.width))×\(Int(view.bounds.height)) pt")
                }
            }
            AccessProbeMonitor.shared.qaShowReopenPrompt(false)
            for (name, prepare, openChange, height) in youScenes {
                prepare()
                var view = FirstRunSetupView(setup: downloading, knowYou: knowYou(), google: google([]), initialStep: .customize,
                                             openDetailedSetup: {}, finish: { _ in }, qaFixture: true)
                view.qaCustomizeChanging = openChange
                view.qaCustomizeBlockedTab = name == "you-change-list-blocked" ? .meet : nil
                add("onboarding-\(name)", AnyView(view.frame(height: height)), size: CGSize(width: FirstRunSetup.width, height: height),
                    scheme: .dark, offscreen: offscreen)
                guard let (_, window) = windows.last else { continue }
                try? await Task.sleep(nanoseconds: 1_000_000_000)
                guard let view = window.contentView else { continue }
                view.layoutSubtreeIfNeeded()
                if let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
                    view.cacheDisplay(in: view.bounds, to: rep)
                    try? rep.representation(using: .png, properties: [:])?
                        .write(to: outDir.appendingPathComponent("onboarding-\(name).png"))
                    print("onboarding-\(name): \(Int(view.bounds.width))×\(Int(view.bounds.height)) pt")
                }
            }
            // Nothing the You scenes chose is left in this binary's own defaults.
            UserDefaults.standard.removePersistentDomain(forName: ProcessInfo.processInfo.processName)
            app.terminate(nil)
        }
        app.run()
    }

    /// Invented: a first day with two meetings, a reminder, a note's to-do and a mail.
    private static var firstMinuteBrief: OnboardingBriefDigest {
        var digest = OnboardingBriefDigest()
        digest.events = [.init(id: "e1", lead: "10:00 AM", title: "STAT 101 study group", sortKey: 1),
                         .init(id: "e2", lead: "2:30 PM", title: "Coffee with Priya", sortKey: 2)]
        digest.reminders = [.init(id: "r1", lead: "Overdue", title: "Return library books", sortKey: 0),
                            .init(id: "r2", lead: "5:00 PM", title: "Pay the phone bill", sortKey: 1)]
        digest.todos = [.init(id: "n1", lead: nil, title: "Email Sam the lab notes", sortKey: 0)]
        digest.mail = [.init(id: "m1", lead: "Dana Quill", title: "Can you send the budget by Friday?", sortKey: 0)]
        digest.reading = [.calendar: .ready, .reminders: .ready, .notes: .ready, .mail: .ready]
        return digest
    }

    /// The You step's saved choice: a persona and the tabs it suggests, or nothing.
    private static func choose(_ persona: QuaysidePersona?) {
        let defaults = UserDefaults.standard
        for key in [WildcardTabs.key, QuaysidePersonaStore.personaKey, QuaysidePersonaStore.ideateKindKey] { defaults.removeObject(forKey: key) }
        if let persona { QuaysidePersonaStore.choose(persona) }
    }

    private static func refusing() -> URLSession {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [NotchQASetup.Refuse.self]
        return URLSession(configuration: configuration)
    }

    private static func add(_ name: String, _ view: AnyView, size: CGSize, scheme: ColorScheme, offscreen: Bool) {
        let window = NSWindow(contentRect: NSRect(origin: CGPoint(x: 80, y: 80), size: size),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = NSAppearance(named: scheme == .light ? .aqua : .darkAqua)
        window.contentView = NSHostingView(rootView: view)
        window.setContentSize(size)
        if !offscreen { window.makeKeyAndOrderFront(nil) }
        windows.append((name, window))
    }
}
#endif

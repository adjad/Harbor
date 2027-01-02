import AppKit
import AVFoundation
import EventKit
import Foundation
import SwiftUI
import UserNotifications

/// In-memory UserDefaults for isolated checks: never registers a cfprefsd suite
/// or leaves a .plist file in ~/Library/Preferences/.
private final class EphemeralDefaults: UserDefaults, @unchecked Sendable {
    private var storage: [String: Any] = [:]
    private let lock = NSLock()

    override func object(forKey defaultName: String) -> Any? {
        lock.lock(); defer { lock.unlock() }; return storage[defaultName]
    }
    override func set(_ value: Any?, forKey defaultName: String) {
        lock.lock(); defer { lock.unlock() }; storage[defaultName] = value
    }
    override func removeObject(forKey defaultName: String) {
        lock.lock(); defer { lock.unlock() }; storage.removeValue(forKey: defaultName)
    }
    override func string(forKey defaultName: String) -> String? { object(forKey: defaultName) as? String }
    override func double(forKey defaultName: String) -> Double { (object(forKey: defaultName) as? NSNumber)?.doubleValue ?? 0 }
    override func bool(forKey defaultName: String) -> Bool { (object(forKey: defaultName) as? NSNumber)?.boolValue ?? false }
    override func set(_ value: Double, forKey defaultName: String) { set(NSNumber(value: value), forKey: defaultName) }
    override func set(_ value: Bool, forKey defaultName: String) { set(NSNumber(value: value), forKey: defaultName) }
    override func removePersistentDomain(forName domainName: String) {
        lock.lock(); defer { lock.unlock() }; storage.removeAll()
    }
    override func synchronize() -> Bool { true }
}

// Pure checks for the first-run window: when it shows, and what step 1 says for
// every engine, model and download state. No window, service or engine.
@main
struct FirstRunSetupChecks {
    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        precondition(condition(), message)
    }

    static let gemma = "gemma-4-E4B-it-oQ4e-mtp"
    /// What the service really sends (setup/guide.py: label · quant).
    static let realLabel = "Gemma 4 E4B · 4-bit (oQ4e) + MTP"

    static func status(ready: Bool = false, bundled: Bool = true, running: Bool = true,
                       available: Bool = true, installed: [String] = [], roles: String = "Ling-3.0-tiny-oQ4e",
                       fits: Bool? = nil, download: Bool = true, warning: String? = nil,
                       modelAction: String? = nil, remoteOnly: Bool = false,
                       roleEndpoint: String = "local") -> SetupStatus {
        let installedJSON = installed.map {
            #"{"id":"\#($0)","label":"\#($0 == gemma ? realLabel : $0)","size_gb":5.5,"fit":"recommended","tested":true,"note":""}"#
        }.joined(separator: ",")
        let json = """
        {"ready":\(ready),"remote_only":\(remoteOnly),
         "hardware":{"chip":"Apple M5 Pro","ram_gb":24,"tier":"comfortable"},
         "omlx":{"installed":true,"running":\(running),"model_dir":null,"min_macos":26,"url":"","admin_url":"","bundled":\(bundled)},
         "bundled_engine":{"available":\(available),"minimum_macos":"26.0","unavailable_reason":\(available ? "null" : "\"Harbor's engine needs macOS 26.\"")},
         "models":{"source":"engine","installed":[\(installedJSON)],"recommended":"\(gemma)","use":null,
                   "warning":\(warning.map { "\"\($0)\"" } ?? "null"),
                   \(fits.map { "\"fits\":\($0)," } ?? "")
                   "recommended_label":"Gemma 4 E4B · 4-bit (oQ4e) + MTP",
                   "download":\(download ? #"{"model":"\#(gemma)","label":"\#(realLabel)","size_gb":5.5,"repo":"Jundot/\#(gemma)","url":"","command":"","install_hf":""}"# : "null"),
                   "embedding_download":null},
         "roles":[{"role":"general","label":"General","model":"\(roles)","endpoint":"\(roleEndpoint)"}],
         "engines":[],
         "checks":[\(modelAction.map { #"{"id":"model","state":"todo","title":"","detail":"\#(warning ?? "")","action":"\#($0)","url":null}"# } ?? "")],
         "disclosure":"","configuration_token":null}
        """
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try! decoder.decode(SetupStatus.self, from: Data(json.utf8))
    }

    static func task(_ state: String, done: Double = 2.5e9, total: Double = 5.5e9, bps: Double = 10e6) -> SetupGuideModel.DownloadTask {
        let json = #"{"model":"\#(gemma)","state":"\#(state)","progress":45,"downloaded_bytes":\#(done),"total_bytes":\#(total),"bytes_per_second":\#(bps),"message":null}"#
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try! decoder.decode(SetupGuideModel.DownloadTask.self, from: Data(json.utf8))
    }

    static func footerOf(_ s: SetupStatus, _ tasks: [SetupGuideModel.DownloadTask], stalled: Bool = false) -> FirstRunBrain.Footer {
        FirstRunBrain.from(status: s, downloads: tasks).footer(stalled: stalled)
    }

    static func main() {
        // Who sees the window: only a Mac that has never run Harbor.
        check(FirstRunSetup.shouldShow { _ in false }, "Fresh Mac shows it")
        for key in [FirstRunSetup.doneKey, FirstRunSetup.setupGuideShownKey, FirstRunSetup.notchTipShownKey] {
            check(!FirstRunSetup.shouldShow { $0 == key }, "\(key) means an existing user")
        }
        var set: [String] = []
        FirstRunSetup.takeOverLaunchPrompts { set.append($0) }
        check(Set(set) == [FirstRunSetup.startedKey, FirstRunSetup.setupGuideShownKey, FirstRunSetup.notchTipShownKey],
              "The old launch tip and card are taken over, and the window is marked started")
        // The notch's offer of Getting to know you stops only once the window's
        // About you was finished or skipped; starting the window doesn't count.
        check(!FirstRunSetup.aboutYouDecidedInWindow { set.contains($0) },
              "Started the window, never reached About you: the notch may still offer it")
        check(FirstRunSetup.aboutYouDecidedInWindow { $0 == FirstRunSetup.aboutYouDecidedKey },
              "Finished or skipped About you: never in the notch")
        // Opened again after setup (Permissions…, a Brief link): hands off the model.
        check(FirstRunSetup.drivesModel(setupDone: false) && !FirstRunSetup.drivesModel(setupDone: true),
              "Only first-run setup switches the model or tests it by itself")
        // The window's setupDone is "not unfinished" (AppDelegate.onboardingContent).
        func drives(_ keys: Set<String>) -> Bool {
            FirstRunSetup.drivesModel(setupDone: !FirstRunSetup.isUnfinished { keys.contains($0) })
        }
        check(!drives([]), "Upgraded from a build without the window (neither key): Permissions… leaves the model alone")
        check(drives([FirstRunSetup.startedKey]), "Fresh install or mid-setup (started, not done): drives the model")
        check(!drives([FirstRunSetup.startedKey, FirstRunSetup.doneKey]), "Finished setup: leaves the model alone")
        // A fresh install marks the window started before it opens, so it drives from the first frame.
        var fresh: Set<String> = []
        FirstRunSetup.takeOverLaunchPrompts { fresh.insert($0) }
        check(drives(fresh), "Fresh install: the launch marks it started, so the window drives the model")
        // Quitting part-way: started and the taken-over keys are set, done is not.
        check(FirstRunSetup.shouldShow { set.contains($0) }, "Quit before finishing: the window opens again")
        check(!FirstRunSetup.shouldShow { set.contains($0) || $0 == FirstRunSetup.doneKey },
              "Closed or finished: never again")
        // Closed early: it opens by itself a few times, then Continue setup and the
        // Dock carry it.
        for reopens in 0..<FirstRunSetup.maxAutomaticReopens {
            check(FirstRunSetup.shouldShow({ set.contains($0) }, reopens: reopens), "Reopen \(reopens + 1) opens it")
        }
        check(!FirstRunSetup.shouldShow({ set.contains($0) }, reopens: FirstRunSetup.maxAutomaticReopens),
              "Past the cap it stops opening at launch")
        check(FirstRunSetup.shouldShow({ _ in false }, reopens: 99), "The cap only counts reopens of a started setup")
        check(FirstRunSetup.isUnfinished { set.contains($0) }, "Started, not done: Continue setup opens the window")
        check(!FirstRunSetup.isUnfinished { set.contains($0) || $0 == FirstRunSetup.doneKey }
              && !FirstRunSetup.isUnfinished { _ in false }, "Done, or never started: the notch card instead")
        // Only the explicit finish ends setup: never a quit, never an early close,
        // whether or not the model is ready (it plays no part any more).
        check(FirstRunSetup.ending(finishing: true, terminating: false) == .finished, "Done — open Harbor finishes it")
        check(FirstRunSetup.ending(finishing: true, terminating: true) == .finished,
              "Done at the same moment as a quit: the explicit finish wins")
        check(FirstRunSetup.ending(finishing: false, terminating: true) == .appQuit,
              "A close while Harbor is ending (Quit & Reopen after Full Disk Access) is the quit")
        check(FirstRunSetup.ending(finishing: false, terminating: false) == .closedEarly, "The red button or ⌘W")
        check(FirstRunSetup.marksDone(.finished), "Finishing marks setup done")
        check(!FirstRunSetup.marksDone(.appQuit), "A quit never marks setup done")
        check(!FirstRunSetup.marksDone(.closedEarly), "An early close never marks setup done, even with Harbor able to answer")
        check(FirstRunSetup.resumesAtNextLaunch(.appQuit) && !FirstRunSetup.resumesAtNextLaunch(.closedEarly)
              && !FirstRunSetup.resumesAtNextLaunch(.finished), "Only a quit under the window resumes uncounted")

        // The relaunch after macOS's Quit & Reopen (or any quit with the window up).
        let quitMidSetup = set + [FirstRunSetup.resumeKey]
        check(FirstRunSetup.shouldShow({ quitMidSetup.contains($0) }, reopens: 0), "Quit with the window up: it comes back")
        check(FirstRunSetup.shouldShow({ quitMidSetup.contains($0) }, reopens: FirstRunSetup.maxAutomaticReopens + 5),
              "Harbor ending under the window comes back even past the cap")
        check(!FirstRunSetup.launchCountsTowardCap { quitMidSetup.contains($0) }, "and never uses up a reopen")
        check(FirstRunSetup.launchCountsTowardCap { set.contains($0) }, "Reopening after an early close counts")
        check(!FirstRunSetup.launchCountsTowardCap { _ in false }, "A fresh Mac's first window isn't a reopen")
        check(!FirstRunSetup.shouldShow { quitMidSetup.contains($0) || $0 == FirstRunSetup.doneKey },
              "Finished users are never pulled back in, even with a leftover resume mark")
        check(!FirstRunSetup.shouldShow { $0 == FirstRunSetup.resumeKey || $0 == FirstRunSetup.notchTipShownKey },
              "A resume mark without a started window (an upgrader) shows nothing")
        // A copy macOS relaunches while the old one is still quitting waits for it
        // instead of handing over to it; a live copy still gets the hand-over.
        check(!FirstRunSetup.waitsForPeerToQuit(resumePending: false, peerShuttingDown: false),
              "A live copy, nothing pending: hand over at once, as before")
        check(FirstRunSetup.waitsForPeerToQuit(resumePending: false, peerShuttingDown: true),
              "The running copy said it is shutting down: wait, then launch")
        check(FirstRunSetup.waitsForPeerToQuit(resumePending: true, peerShuttingDown: false),
              "Setup expects a relaunch (Quit & Reopen after Full Disk Access): wait, then launch")
        check(FirstRunSetup.peerQuitWait > 20 && FirstRunSetup.peerQuitWait <= 30,
              "The wait outlasts the old copy's 20 s shutdown bound, and stays bounded")
        // Before System Settings opens for Full Disk Access.
        var marked: [String] = []
        FirstRunSetup.expectRelaunch({ set.contains($0) }, { marked.append($0) })
        check(marked == [FirstRunSetup.resumeKey], "Mid-setup: opening Full Disk Access marks setup to come back")
        marked = []
        FirstRunSetup.expectRelaunch({ set.contains($0) || $0 == FirstRunSetup.doneKey }, { marked.append($0) })
        FirstRunSetup.expectRelaunch({ _ in false }, { marked.append($0) })
        check(marked.isEmpty, "Finished, or an upgrader opening Permissions…: nothing marked")
        check(FirstRunPermissions.fullDiskAccessRelaunchNote.contains("quit and reopen")
              && FirstRunPermissions.fullDiskAccessRelaunchNote.contains("picks up right here"),
              "The Full Disk Access row says no restart is needed, that Quit & Reopen can wait, and setup picks up here")
        check(FirstRunSetup.canAnswer(ready: false, remoteOnly: true), "Remote-only (Cloud Everything) counts as able to answer")
        check(FirstRunSetup.canAnswer(ready: true, remoteOnly: false) && !FirstRunSetup.canAnswer(ready: false, remoteOnly: false),
              "Otherwise only a ready local model can answer")
        // No Harbor notification while the setup window is on screen.
        check(!FirstRunSetup.notifiesReady(promised: true, windowUp: true, windowMinimized: false),
              "Window up, even behind System Settings or the browser: no notification")
        check(FirstRunSetup.notifiesReady(promised: true, windowUp: true, windowMinimized: true),
              "Window minimized: notify")
        check(FirstRunSetup.notifiesReady(promised: true, windowUp: false, windowMinimized: false),
              "Window closed or finished: notify")
        check(!FirstRunSetup.notifiesReady(promised: false, windowUp: false, windowMinimized: false),
              "Never promised: never")

        // Every launch: Harbor can't answer and no window is up → the quiet cue, never the full card.
        check(FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: false) == .later, "Not set up: the ! cue")
        check(FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: true) == .hidden, "Not over the first-run window")
        check(FirstRunSetup.setupCue(.open, canAnswer: false, firstRunWindowUp: false) == .open, "An open card is left alone")
        check(FirstRunSetup.setupCue(.later, canAnswer: true, firstRunWindowUp: false) == .hidden, "Ready: the cue goes")
        check(FirstRunSetup.setupCue(.open, canAnswer: true, firstRunWindowUp: false) == .open, "Ready: an open card waits for Done")
        check(FirstRunSetup.setupCue(.hidden, canAnswer: true, firstRunWindowUp: false) == .hidden, "Ready: nothing to show")
        check(FirstRunSetup.setupCue(.ready, canAnswer: true, firstRunWindowUp: false) == .ready,
              "Ready: the ready dot stays until the panel opens")
        check(FirstRunSetup.setupCue(.ready, canAnswer: false, firstRunWindowUp: false) == .later
              && FirstRunSetup.setupCue(.ready, canAnswer: false, firstRunWindowUp: true) == .hidden,
              "Can't answer again: the ready dot gives way to the ! cue (none over the window)")

        // A Mac that finished setup: Harbor answers a little before its model does at every
        // launch, and that wait is not "isn't set up". No cue until it has lasted.
        check(FirstRunSetup.warmUpGrace == 90, "A minute and a half of warm-up")
        check(FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: false,
                                     setupFinished: true, notReadyFor: 0) == .hidden
              && FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: false,
                                        setupFinished: true, notReadyFor: 89) == .hidden,
              "Finished setup, model warming up: no ! cue")
        check(FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: false,
                                     setupFinished: true, notReadyFor: 90) == .later,
              "Finished setup, still can't answer after the grace: the ! cue")
        check(FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: false,
                                     setupFinished: false, notReadyFor: 0) == .later,
              "Unfinished setup: the cue at once, as before")
        check(FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: true,
                                     setupFinished: true, notReadyFor: 600) == .hidden
              && FirstRunSetup.setupCue(.hidden, canAnswer: false, firstRunWindowUp: true,
                                        setupFinished: false, notReadyFor: 0) == .hidden,
              "Never over the first-run window, finished or not")
        check(FirstRunSetup.setupCue(.open, canAnswer: false, firstRunWindowUp: false,
                                     setupFinished: true, notReadyFor: 0) == .open
              && FirstRunSetup.setupCue(.later, canAnswer: false, firstRunWindowUp: false,
                                        setupFinished: true, notReadyFor: 0) == .later,
              "A card or cue the person already has is left alone during warm-up")
        check(FirstRunSetup.setupCue(.ready, canAnswer: false, firstRunWindowUp: false,
                                     setupFinished: true, notReadyFor: 0) == .hidden,
              "The ready dot never outlives readiness, and warm-up puts no cue in its place")
        check(FirstRunSetup.setupCue(.later, canAnswer: true, firstRunWindowUp: false,
                                     setupFinished: true, notReadyFor: 30) == .hidden
              && FirstRunSetup.setupCue(.open, canAnswer: true, firstRunWindowUp: false,
                                        setupFinished: true, notReadyFor: 30) == .open,
              "Ready clears the cue exactly as before")
        // The same grace for the menu bar's Finish Setup…: not known yet, so it doesn't flash.
        let warmedUp: Bool? = FirstRunSetup.knownCanAnswer(true, setupFinished: true, notReadyFor: 0)
        let warming: Bool? = FirstRunSetup.knownCanAnswer(false, setupFinished: true, notReadyFor: 30)
        let neverCame: Bool? = FirstRunSetup.knownCanAnswer(false, setupFinished: true, notReadyFor: 90)
        let midSetup: Bool? = FirstRunSetup.knownCanAnswer(false, setupFinished: false, notReadyFor: 0)
        check(warmedUp == .some(true), "Can answer: known at once")
        check(warming == nil, "Warm-up reads as not known yet")
        check(neverCame == .some(false), "Past the grace it is the answer")
        check(midSetup == .some(false), "During an unfinished setup it is the answer from the start")
        check(!FirstRunSetup.menuOffersSetup(
                  canAnswer: FirstRunSetup.knownCanAnswer(false, setupFinished: true, notReadyFor: 30),
                  card: .hidden, firstRunWindowUp: false, unfinished: false)
              && FirstRunSetup.menuOffersSetup(
                  canAnswer: FirstRunSetup.knownCanAnswer(false, setupFinished: true, notReadyFor: 120),
                  card: .hidden, firstRunWindowUp: false, unfinished: false),
              "Finish Setup… stays out of the menu while the model warms up, and shows if it never arrives")
        // The gate that holds Harbor back during an unfinished setup is told at once, as before.
        check(FirstRunSetup.gatesUse(setupUnfinished: true,
                                     canAnswer: FirstRunSetup.knownCanAnswer(false, setupFinished: false, notReadyFor: 0)),
              "An unfinished setup still waits for its model from the first answer")

        // The menu bar icon's Finish Setup…: only while setup is under way.
        func menuSetup(_ canAnswer: Bool?, _ card: NotchSetupCard, window: Bool = false, unfinished: Bool = false) -> Bool {
            FirstRunSetup.menuOffersSetup(canAnswer: canAnswer, card: card, firstRunWindowUp: window, unfinished: unfinished)
        }
        check(menuSetup(false, .hidden), "Harbor can't answer: Finish Setup… shows")
        check(menuSetup(nil, .later) && menuSetup(true, .open), "A setup cue or an open card: it shows")
        check(menuSetup(nil, .hidden, window: true) && menuSetup(true, .hidden, unfinished: true),
              "The first-run window is up, or was left unfinished: it shows")
        check(!menuSetup(true, .hidden), "Set up: it hides (Settings › Models changes the model)")
        check(!menuSetup(true, .ready), "The ready dot is not setup under way")
        check(!menuSetup(nil, .hidden), "Before the service first answers: nothing shown by itself")

        // Permission rows: their state in a word, and Contacts only once it helps.
        check(FirstRunPermissions.label(.calendar, .notAsked) == "Not set"
              && FirstRunPermissions.label(.calendar, .allowed) == "Allowed"
              && FirstRunPermissions.label(.calendar, .notAllowed, calendarAddOnly: false) == "Denied"
              && FirstRunPermissions.label(.fullDiskAccess, .notAllowed) == "Needs System Settings",
              "Not set, Allowed, Denied, Needs System Settings")
        // Calendar set to Add Events Only: Harbor is already on in System Settings, so
        // neither "Denied" nor "switch Harbor on" is true. Still not allowed, still Settings.
        check(FirstRunPermissions.isAddOnly(.calendar, .notAllowed, calendarAddOnly: true)
              && !FirstRunPermissions.isAddOnly(.calendar, .notAllowed, calendarAddOnly: false)
              && !FirstRunPermissions.isAddOnly(.reminders, .notAllowed, calendarAddOnly: true)
              && !FirstRunPermissions.isAddOnly(.calendar, .notAsked, calendarAddOnly: true)
              && !FirstRunPermissions.isAddOnly(.calendar, .allowed, calendarAddOnly: true),
              "Add-only is the Calendar row, not allowed, with macOS saying write-only; nothing else")
        check(FirstRunPermissions.label(.calendar, .notAllowed, calendarAddOnly: true) == "Add only"
              && FirstRunPermissions.label(.reminders, .notAllowed, calendarAddOnly: true) == "Denied"
              && FirstRunPermissions.label(.calendar, .allowed, calendarAddOnly: true) == "Allowed"
              && FirstRunPermissions.label(.calendar, .notAsked, calendarAddOnly: true) == "Not set",
              "Add-only Calendar reads Add only, never Denied; Reminders and the other states are unchanged")
        let addOnlyDetail = FirstRunPermissions.eventKitDetail(.calendar, base: "", state: .notAllowed, unanswered: false,
                                                               calendarAddOnly: true)
        check(addOnlyDetail.contains("only add events") && addOnlyDetail.contains("Options")
              && addOnlyDetail.contains("Full Access") && addOnlyDetail.contains("Privacy & Security > Calendars")
              && addOnlyDetail.contains("Open System Settings")
              && !addOnlyDetail.contains("Harbor is off") && !addOnlyDetail.contains("switch Harbor on"),
              "Setup's Calendar row says to choose Full Access under Options, not to switch Harbor on")
        check(FirstRunPermissions.eventKitDetail(.reminders, base: "", state: .notAllowed, unanswered: false,
                                                 calendarAddOnly: true)
              == FirstRunPermissions.eventKitDetail(.reminders, base: "", state: .notAllowed, unanswered: false,
                                                    calendarAddOnly: false)
              && FirstRunPermissions.eventKitDetail(.calendar, base: "Your day.", state: .allowed, unanswered: false,
                                                    calendarAddOnly: true) == "Your day.",
              "Reminders has no add-only setting, and an allowed Calendar keeps its purpose")
        let addOnlyNext = NotchPermissionPage.next(.calendar, .notAllowed, calendarAddOnly: true)
        check(addOnlyNext == NotchPermissionPage.calendarAddOnlyNote && addOnlyNext.contains("Options")
              && addOnlyNext.contains("Full Access") && !addOnlyNext.contains("switch on Harbor"),
              "The notch's page says the same")
        check(NotchPermissionPage.next(.calendar, .notAllowed, calendarAddOnly: false).contains("switch on Harbor")
              && NotchPermissionPage.next(.reminders, .notAllowed, calendarAddOnly: true).contains("switch on Harbor")
              && NotchPermissionPage.next(.calendar, .allowed, calendarAddOnly: true)
                  == NotchPermissionPage.next(.calendar, .allowed, calendarAddOnly: false),
              "A Calendar that is really off, Reminders, and an allowed Calendar read as before")
        // Start over reaches Calendar and Reminders too: a grant saved for an older copy shows as on.
        typealias Page = NotchPermissionPage
        check(Page.canStartOver(.calendar, .notAllowed, calendarAddOnly: false)
              && Page.canStartOver(.reminders, .notAllowed)
              && Page.canStartOver(.reminders, .notAllowed, calendarAddOnly: true)
              && !Page.canStartOver(.calendar, .notAllowed, calendarAddOnly: true)
              && Page.canStartOver(.calendar, .notAsked, unanswered: true)
              && Page.canStartOver(.reminders, .notAsked, unanswered: true)
              && !Page.canStartOver(.calendar, .notAsked) && !Page.canStartOver(.calendar, .allowed, unanswered: true)
              && !Page.canStartOver(.reminders, .allowed) && !Page.canStartOver(.mail, .notAllowed)
              && !Page.canStartOver(.contacts, .notAsked, unanswered: true)
              && Page.canStartOver(.screenRecording, .notAllowed) && Page.canStartOver(.accessibility, .notAllowed)
              && !Page.canStartOver(.screenRecording, .notAsked, unanswered: true),
              "Start over: Calendar and Reminders when denied (not add-only) or unanswered; the old two when denied")
        check(Page.next(.calendar, .notAllowed, calendarAddOnly: false).hasSuffix(Page.startOverNote)
              && Page.next(.reminders, .notAllowed, calendarAddOnly: false).hasSuffix(Page.startOverNote)
              && Page.next(.calendar, .notAllowed, calendarAddOnly: true) == Page.calendarAddOnlyNote
              && Page.next(.calendar, .notAsked, unanswered: true).contains("press Start over")
              && Page.next(.mail, .notAsked, unanswered: true).contains("Quit and reopen Harbor"),
              "the sentence under a denied or unanswered Calendar or Reminders row offers Start over")
        let harbor = HarborReset.bundleID
        check(Permissions.startOverArguments(.calendar, bundleID: harbor) == ["reset", "Calendar", harbor]
              && Permissions.startOverArguments(.reminders, bundleID: harbor) == ["reset", "Reminders", harbor]
              && Permissions.startOverArguments(.screenRecording, bundleID: harbor) == ["reset", "ScreenCapture", harbor]
              && Permissions.startOverArguments(.calendar, bundleID: "com.example.other") == nil
              && Permissions.startOverArguments(.reminders, bundleID: nil) == nil
              && Permissions.startOverArguments(.mail, bundleID: harbor) == nil
              && Permissions.staleGrant(.calendar)?.promptedKey == nil
              && Permissions.staleGrant(.accessibility)?.promptedKey == Permissions.accessibilityPromptedKey,
              "tccutil resets only Harbor's own bundle, with Calendar and Reminders' service names")
        check(Permissions.asksDirectly(.calendar, status: .notDetermined) && Permissions.asksDirectly(.reminders, status: .notDetermined)
              && !Permissions.asksDirectly(.calendar, status: .denied) && !Permissions.asksDirectly(.reminders, status: .fullAccess)
              && !Permissions.asksDirectly(.contacts, status: .notDetermined) && !Permissions.asksDirectly(.mail, status: .notDetermined),
              "Allow… on a Brief row asks macOS straight away only for undecided Calendar and Reminders")
        check(NotchPermissionPage.action(.calendar, .notAllowed) == .openSettings
              && FirstRunPermissions.eventKitClick(.writeOnly) == .openSettings
              && FirstRunPermissions.isDecided(.notAllowed),
              "Add-only is still not allowed, and its button still opens System Settings")
        check([.allowed, .notAllowed, .notOnThisMac].allSatisfy(FirstRunPermissions.isDecided)
              && ![.notAsked, .checking].contains(where: FirstRunPermissions.isDecided), "Decided means macOS has an answer")
        check(FirstRunPermissions.contactsUseful(messagesReadable: false) && FirstRunPermissions.contactsUseful(messagesReadable: true),
              "Contacts is always useful independently of Messages / Full Disk Access")

        // The Calendar and Reminders buttons: macOS asks once, so a turned-down row opens its page instead.
        check(FirstRunPermissions.eventKitClick(.notDetermined) == .ask
              && FirstRunPermissions.eventKitClick(.fullAccess) == .alreadyAllowed
              && [.denied, .restricted, .writeOnly].allSatisfy { FirstRunPermissions.eventKitClick($0) == .openSettings },
              "Undecided: ask macOS; allowed: nothing; denied, restricted or write-only: System Settings")
        check(FirstRunPermissions.eventKitUnanswered(before: .notDetermined, after: .notDetermined)
              && !FirstRunPermissions.eventKitUnanswered(before: .notDetermined, after: .fullAccess)
              && !FirstRunPermissions.eventKitUnanswered(before: .notDetermined, after: .denied)
              && !FirstRunPermissions.eventKitUnanswered(before: .denied, after: .denied),
              "An ask that leaves macOS with no answer is reported; a Don't Allow is an answer")
        // 2026-11-18: a yes the request reported counts in the ask's own bookkeeping while the status lags.
        check(FirstRunPermissions.effectiveStatus(.notDetermined, grantedThisLaunch: true) == .fullAccess
              && FirstRunPermissions.effectiveStatus(.notDetermined, grantedThisLaunch: false) == .notDetermined
              && FirstRunPermissions.effectiveStatus(.denied, grantedThisLaunch: true) == .denied,
              "A confirmed yes reads as full access; nothing else changes")
        // Start over drops macOS's answer, so a yes noted earlier in the launch is forgotten with it.
        FirstRunPermissions.noteGranted(.event)
        FirstRunPermissions.noteGranted(.reminder)
        FirstRunPermissions.forgetGranted(.calendar)
        check(!FirstRunPermissions.isGrantedThisLaunch(.event) && FirstRunPermissions.isGrantedThisLaunch(.reminder),
              "Start over for Calendar forgets only Calendar's yes")
        FirstRunPermissions.forgetGranted(.reminders)
        check(!FirstRunPermissions.isGrantedThisLaunch(.reminder), "Start over for Reminders forgets Reminders' yes")
        // 2026-12-07: the rows show macOS's status as it is, never this launch's yes.
        FirstRunPermissions.noteGranted(.event)
        FirstRunPermissions.noteGranted(.reminder)
        // macOS stood in for, still saying not decided after the yes: the rows must say so.
        let undecided: (EKEntityType) -> EKAuthorizationStatus = { _ in .notDetermined }
        check(FirstRunPermissions.isGrantedThisLaunch(.event) && FirstRunPermissions.isGrantedThisLaunch(.reminder)
              && FirstRunPermissions.eventKitStatus(.event, raw: undecided) == .notDetermined
              && FirstRunPermissions.eventKitState(.event, raw: undecided) == .notAsked
              && FirstRunPermissions.eventKitState(.reminder, raw: undecided) == .notAsked,
              "A yes macOS hasn't recorded never shows as Allowed: the row stays Not set, with Allow")
        check(FirstRunPermissions.eventKitState(.event, raw: { _ in .fullAccess }) == .allowed
              && FirstRunPermissions.eventKitState(.reminder, raw: { _ in .denied }) == .notAllowed
              && FirstRunPermissions.eventKitState(.event, raw: { _ in .writeOnly }) == .notAllowed,
              "Allowed only when macOS says full access")
        // Build 179, the owner: Day read Calendar and Reminders while the rows said "Not set",
        // and Allow did nothing. A row now goes by what a new store really sees.
        typealias Proof = FirstRunPermissions.EventKitProof
        check(FirstRunPermissions.eventKitState(status: .notDetermined, proof: .reads) == .allowed,
              "A stale not-decided status with a store that does read: Allowed")
        check(FirstRunPermissions.eventKitState(status: .notDetermined, proof: .readsNothing) == .notAsked
              && FirstRunPermissions.eventKitState(status: .notDetermined, proof: nil) == .notAsked,
              "Not decided and nothing read: Not set, with Allow")
        check(FirstRunPermissions.eventKitState(status: .notDetermined, proof: nil, previous: .allowed) == .allowed
              && FirstRunPermissions.eventKitState(status: .notDetermined, proof: .readsNothing, previous: .allowed) == .notAsked,
              "A read that didn't answer keeps a proven Allowed; one that reads nothing drops it")
        check(FirstRunPermissions.eventKitState(status: .writeOnly, proof: .reads) == .notAllowed
              && FirstRunPermissions.eventKitState(status: .denied, proof: .reads) == .notAllowed
              && FirstRunPermissions.eventKitState(status: .restricted, proof: .reads) == .notAllowed
              && FirstRunPermissions.eventKitState(status: .fullAccess, proof: .readsNothing) == .allowed,
              "Add only, denied and restricted stay Not allowed whatever a read says; full access is Allowed")
        // macOS said yes this launch, yet nothing reads: the stale-grant line and Start over.
        check(FirstRunPermissions.eventKitStaleGrant(status: .notDetermined, proof: .readsNothing, grantedThisLaunch: true)
              && !FirstRunPermissions.eventKitStaleGrant(status: .notDetermined, proof: .reads, grantedThisLaunch: true)
              && !FirstRunPermissions.eventKitStaleGrant(status: .notDetermined, proof: nil, grantedThisLaunch: true)
              && !FirstRunPermissions.eventKitStaleGrant(status: .notDetermined, proof: .readsNothing, grantedThisLaunch: false)
              && !FirstRunPermissions.eventKitStaleGrant(status: .denied, proof: .readsNothing, grantedThisLaunch: true),
              "Stale grant only for a yes this launch that a read can't back")
        let staleLine = FirstRunPermissions.eventKitDetail(.calendar, base: "Your day.", state: .notAsked, unanswered: false,
                                                           staleGrant: true)
        check(staleLine == FirstRunPermissions.eventKitStaleGrantNote(.calendar) && staleLine.contains("Start over")
              && staleLine.contains("older copy") && staleLine.contains("your calendar")
              && FirstRunPermissions.eventKitStaleGrantNote(.reminders).contains("your reminders"),
              "Setup's row says the yes went to an older copy and to Start over")
        check(NotchPermissionPage.canStartOver(.calendar, .notAsked, staleGrant: true)
              && NotchPermissionPage.canStartOver(.reminders, .notAsked, staleGrant: true)
              && !NotchPermissionPage.canStartOver(.calendar, .notAsked)
              && NotchPermissionPage.next(.reminders, .notAsked, staleGrant: true)
                  == FirstRunPermissions.eventKitStaleGrantNote(.reminders),
              "The notch page offers Start over with the same line")
        // The proof let Harbor in but the reader still found nothing: quit and reopen, not an empty Day.
        check(FirstRunPermissions.eventKitNeedsRelaunch(status: .notDetermined, state: .allowed, fetchFailed: true)
              && !FirstRunPermissions.eventKitNeedsRelaunch(status: .fullAccess, state: .allowed, fetchFailed: true)
              && !FirstRunPermissions.eventKitNeedsRelaunch(status: .notDetermined, state: .allowed, fetchFailed: false)
              && !FirstRunPermissions.eventKitNeedsRelaunch(status: .notDetermined, state: .notAsked, fetchFailed: true),
              "Quit and reopen only when the proof let Harbor in and its read failed")
        check(FirstRunPermissions.eventKitDetail(.calendar, base: "Your day.", state: .allowed, unanswered: false,
                                                 needsRelaunch: true) == "Quit and reopen Harbor so it can use your calendar."
              && NotchPermissionPage.next(.reminders, .allowed, needsRelaunch: true)
                  == "Quit and reopen Harbor so it can use your reminders."
              && NotchPermissionPage.next(.reminders, .allowed) == "Harbor has this. There's nothing to do.",
              "Setup and the notch page say the same relaunch line")
        // The rows' rule is the readers' rule.
        for status in [EKAuthorizationStatus.notDetermined, .fullAccess, .denied, .restricted, .writeOnly] {
            for proof in [Proof.reads, .readsNothing] {
                check((FirstRunPermissions.eventKitState(status: status, proof: proof) == .allowed)
                      == RemindersWriter.Access.readable(status: status, proof: proof),
                      "A row says Allowed exactly when the readers may read (\(status.rawValue), \(proof))")
            }
        }
        // The read itself: bounded and one at a time, like Full Disk Access's.
        final class ProofBox: @unchecked Sendable { var answer: Proof?; var calls = 0 }
        func proofOffMain(_ seconds: Double, _ gate: FullDiskAccessProbeGate, _ box: ProofBox,
                          _ probe: @escaping @Sendable () -> Proof) -> Proof? {
            let done = DispatchSemaphore(value: 0)
            Task.detached {
                box.answer = await FirstRunPermissions.eventKitProofOffMain(.event, within: seconds, gate: gate) {
                    box.calls += 1
                    return probe()
                }
                done.signal()
            }
            done.wait()
            return box.answer
        }
        let proofGate = FullDiskAccessProbeGate()
        check(proofOffMain(30, proofGate, ProofBox()) { .reads } == .reads && !proofGate.inFlight,
              "A Calendar read that answers gives its answer")
        let proofHeld = DispatchSemaphore(value: 0)
        check(proofOffMain(0.2, proofGate, ProofBox()) { proofHeld.wait(); return .reads } == nil && proofGate.inFlight,
              "A stalled Calendar read gives up at its deadline")
        let proofSkipped = ProofBox()
        check(proofOffMain(30, proofGate, proofSkipped) { .reads } == nil && proofSkipped.calls == 0,
              "While it is stuck no second read starts")
        proofHeld.signal()
        for _ in 0..<500 where proofGate.inFlight { Thread.sleep(forTimeInterval: 0.01) }
        check(FirstRunPermissions.eventKitGates[.event] !== FirstRunPermissions.eventKitGates[.reminder]
              && FirstRunPermissions.eventKitGates[.event] != nil && FirstRunPermissions.eventKitGates[.reminder] != nil,
              "Calendar and Reminders each have their own gate")
        // Auditor note on build 180: a proof read that never returns must not hold the row
        // until relaunch. The EventKit gates give such a read up after readAbandonAfter.
        let abandon = RemindersWriter.Access.readAbandonAfter
        check(FirstRunPermissions.eventKitGates[.event]?.abandonAfter == abandon
              && FirstRunPermissions.eventKitGates[.reminder]?.abandonAfter == abandon
              && FullDiskAccessProbeGate.shared.abandonAfter == nil,
              "The EventKit gates give a hung read up; Full Disk Access's keeps one blocked thread")
        let hungGate = FullDiskAccessProbeGate(abandonAfter: abandon)
        let first = hungGate.claim(now: 1000)
        check(first != nil && hungGate.claim(now: 1000 + abandon - 1) == nil && !hungGate.hung(now: 1000 + abandon - 1),
              "Before the limit a running read holds the gate and is not hung")
        check(hungGate.hung(now: 1000 + abandon), "At the limit the running read counts as hung")
        let second = hungGate.claim(now: 1000 + abandon)
        check(second != nil && second != first && hungGate.hung(now: 1000 + abandon),
              "At the limit a new read may start, and the given-up one still counts as hung")
        hungGate.leave(first!)
        check(hungGate.inFlight && !hungGate.hung(now: 1000 + abandon + 1),
              "The given-up read returning late leaves the new read's claim alone and ends the hang")
        hungGate.leave(second!)
        check(!hungGate.inFlight, "The new read's own return frees the gate")
        let pile = FullDiskAccessProbeGate(abandonAfter: 1)
        var t: TimeInterval = 0
        var claims = 0
        while pile.claim(now: t) != nil && claims < 10 { claims += 1; t += 1 }
        check(claims == FullDiskAccessProbeGate.maxAbandoned + 1,
              "Reads that all hang stop at \(FullDiskAccessProbeGate.maxAbandoned) given up (\(claims) claims)")
        let fdaGate = FullDiskAccessProbeGate()
        _ = fdaGate.claim(now: 0)
        check(fdaGate.claim(now: 10_000) == nil && !fdaGate.hung(now: 10_000),
              "Full Disk Access's gate never gives a read up")
        // While a read has hung, the row keeps nothing from before: "not decided" shows
        // Not set with Allow again, instead of an Allowed nothing can check.
        check(FirstRunPermissions.eventKitPrevious(.allowed, probeHung: true) == nil
              && FirstRunPermissions.eventKitPrevious(.allowed, probeHung: false) == .allowed,
              "A hung read drops the kept answer")
        check(FirstRunPermissions.eventKitState(status: .notDetermined, proof: nil,
                                                previous: FirstRunPermissions.eventKitPrevious(.allowed, probeHung: true))
                  == .notAsked
              && FirstRunPermissions.eventKitState(status: .notDetermined, proof: nil,
                                                   previous: FirstRunPermissions.eventKitPrevious(.allowed, probeHung: false))
                  == .allowed,
              "A hung Calendar read leaves the row at Not set, so Allow can be pressed again")
        for status in [EKAuthorizationStatus.denied, .restricted, .writeOnly] {
            for hung in [true, false] {
                check(FirstRunPermissions.eventKitState(status: status, proof: nil,
                                                        previous: FirstRunPermissions.eventKitPrevious(.allowed, probeHung: hung))
                          == .notAllowed,
                      "A kept Allowed never outlives a denied, restricted or add-only status (\(status.rawValue), hung \(hung))")
            }
        }
        FirstRunPermissions.forgetGranted(.calendar)
        FirstRunPermissions.forgetGranted(.reminders)
        // An Automation question nobody answers: "Asking…" while it is new, then Ask again.
        // 2026-11-13, a tester on 0.5.0: one click on Allow for Reminders showed no
        // question. An ask macOS leaves unanswered is made once more by the same
        // click, and an answer of any kind is never asked over.
        check(FirstRunPermissions.eventKitAsksAgain(before: .notDetermined, after: .notDetermined, tries: 1)
              && !FirstRunPermissions.eventKitAsksAgain(before: .notDetermined, after: .notDetermined,
                                                        tries: FirstRunPermissions.eventKitTries)
              && !FirstRunPermissions.eventKitAsksAgain(before: .notDetermined, after: .fullAccess, tries: 1)
              && !FirstRunPermissions.eventKitAsksAgain(before: .notDetermined, after: .denied, tries: 1)
              && !FirstRunPermissions.eventKitAsksAgain(before: .notDetermined, after: .writeOnly, tries: 1),
              "An unanswered Calendar or Reminders ask is made once more, an answered one never")
        // A Calendar or Reminders question still up lets its row go like Mail & Notes.
        check(FirstRunPermissions.allowTitle(.reminders, asking: false, waiting: true) == "Ask again"
              && FirstRunPermissions.allowTitle(.calendar, asking: true, waiting: false) == "Asking…"
              && NotchPermissionPage.action(.reminders, .notAsked, waiting: true) == .askAgain
              && NotchPermissionPage.next(.reminders, .notAsked, waiting: true) == FirstRunPermissions.automationWaitingNote,
              "A Reminders question that is still up can be asked again and says where it is")
        check(FirstRunPermissions.allowTitle(.mail, asking: true, waiting: false) == "Asking…"
              && FirstRunPermissions.allowTitle(.mail, asking: true, waiting: true) == "Asking…"
              && FirstRunPermissions.allowTitle(.mail, asking: false, waiting: true) == "Ask again"
              && FirstRunPermissions.allowTitle(.messages, asking: false, waiting: true) == "Ask again"
              && FirstRunPermissions.allowTitle(.mail, asking: false, waiting: false) == "Allow"
              && FirstRunPermissions.allowTitle(.fullDiskAccess, asking: false, waiting: false) == "Open System Settings",
              "A question still up after the wait reads Ask again; a new one reads Asking…")
        check(FirstRunPermissions.automationPatience >= .seconds(5) && FirstRunPermissions.automationPatience <= .seconds(30)
              && FirstRunPermissions.automationWaitingNote.contains("Ask again"),
              "The row is let go after a short wait and says how to get the question back")
        let remindersBase = "What's due."
        let denied = FirstRunPermissions.eventKitDetail(.reminders, base: remindersBase, state: .notAllowed, unanswered: false)
        let silent = FirstRunPermissions.eventKitDetail(.reminders, base: remindersBase, state: .notAsked, unanswered: true)
        check(denied.contains("Privacy & Security > Reminders") && denied.contains("Open System Settings")
              && FirstRunPermissions.eventKitDetail(.calendar, base: "", state: .notAllowed, unanswered: false,
                                                    calendarAddOnly: false)
                  .contains("Privacy & Security > Calendars")
              && silent.contains("didn't show its question") && silent.contains("Quit and reopen Harbor")
              && FirstRunPermissions.eventKitDetail(.reminders, base: remindersBase, state: .notAsked, unanswered: false) == remindersBase
              && FirstRunPermissions.eventKitDetail(.reminders, base: remindersBase, state: .allowed, unanswered: true) == remindersBase,
              "Reminders row: denied says where to switch it on, a silent ask says what to do, otherwise its purpose")
        check(FirstRunSetupView.settingsPane(.reminders).hasSuffix("Privacy_Reminders")
              && FirstRunSetupView.settingsPane(.calendar).hasSuffix("Privacy_Calendars"),
              "Each row opens its own privacy page")
        // Readers never ask: an undecided Calendar or Reminders is a reason, never a request.
        for source in [RemindersWriter.Access.Source.calendar, .reminders] {
            let unasked = RemindersWriter.Access.passive(status: .notDetermined, source: source)
            check(!unasked.needsRequest && !unasked.syncing && !unasked.authorized
                  && unasked.reasonKind == source.reasonKind && unasked.reason?.contains("Review next to Mac permissions") == true && unasked.reason?.contains("Permissions…") == false,
                  "\(source.name) undecided: says where to allow it, asks nothing")
            check(RemindersWriter.Access.passive(status: .authorized, source: source).authorized, "\(source.name) allowed reads")
            let denied = RemindersWriter.Access.passive(status: .deniedOrRestricted, source: source)
            check(!denied.needsRequest && denied.reason?.contains("turned off") == true, "\(source.name) denied: Settings")
        }
        // A Brief, Day or Ask link for a permission opens the notch's page on it; any
        // other System Settings page still opens directly, under its own words.
        check(NotchPermissionPage.item(forFix: BriefDetail.calendarsAccess.url) == .calendar
              && NotchPermissionPage.item(forFix: BriefDetail.remindersAccess.url) == .reminders
              && NotchPermissionPage.item(forFix: BriefDetail.automationAccess.url) == .mail
              && NotchPermissionPage.item(forFix: BriefDetail.fullDiskAccess.url) == .fullDiskAccess
              && NotchPermissionPage.item(forFix: BriefDetail.contactsAccess.url) == .contacts
              && NotchPermissionPage.item(forFix: Permissions.contactsAccess.url) == .contacts,
              "Every permission link names its permission")
        check(NotchPermissionPage.item(forFix: BriefDetail.internetAccounts.url) == nil
              && NotchPermissionPage.item(forFix: BriefDetail.googleSettings.url) == nil,
              "Internet Accounts and Google aren't permissions")
        check(Permissions.fixLabel(BriefDetail.calendarsAccess) == Permissions.allowLabel
              && Permissions.fixLabel(BriefDetail.fullDiskAccess) == Permissions.allowLabel
              && Permissions.fixLabel(BriefDetail.internetAccounts) == BriefDetail.internetAccounts.label
              && Permissions.fixLabel(BriefDetail.googleSettings) == BriefDetail.googleSettings.label,
              "A link says Allow… when it opens the page, and where it goes otherwise")
        // The page: every permission says what it is for, and the button fits its state.
        for item in FirstRunPermissions.Item.allCases {
            check(!NotchPermissionPage.title(item).isEmpty && !NotchPermissionPage.purpose(item).isEmpty
                  && !NotchPermissionPage.symbol(item).isEmpty, "\(item.rawValue) says what it is")
            check(NotchPermissionPage.action(item, .allowed) == nil && NotchPermissionPage.action(item, .checking) == nil
                  && NotchPermissionPage.action(item, .notOnThisMac) == nil, "\(item.rawValue) with nothing to do offers nothing")
            check(NotchPermissionPage.action(item, .notAllowed) == .openSettings, "\(item.rawValue) turned down: System Settings")
            check(!NotchPermissionPage.answersInPlace(item, .notAllowed), "\(item.rawValue): a Settings page has no answer to wait for")
            check(NotchPermissionPage.order(focus: item).first == item
                  && Set(NotchPermissionPage.order(focus: item)) == Set(FirstRunPermissions.Item.allCases)
                  && NotchPermissionPage.order(focus: item).count == FirstRunPermissions.Item.allCases.count,
                  "\(item.rawValue) leads a page that still lists each once")
            for state in [FirstRunPermissions.State.notAsked, .notAllowed, .allowed, .notOnThisMac] {
                for addOnly in [false, true] {
                    check(!NotchPermissionPage.next(item, state, calendarAddOnly: addOnly).isEmpty,
                          "\(item.rawValue) says what happens next")
                }
            }
        }
        check(NotchPermissionPage.action(.fullDiskAccess, .notAsked) == .openSettings
              && NotchPermissionPage.action(.calendar, .notAsked) == .allow
              && NotchPermissionPage.action(.mail, .notAsked, waiting: true) == .askAgain
              && NotchPermissionPage.action(.contacts, .notAsked, contactsWait: true) == nil,
              "Full Disk Access has no question; a waiting question can be asked again; Contacts can wait for Full Disk Access")
        // One line each: which row explains itself without a click.
        func open(_ choice: NotchPermissionPage.RowChoice = .automatic, focus: FirstRunPermissions.Item? = nil,
                  reporting: FirstRunPermissions.Item? = nil, fda: FirstRunPermissions.State = .allowed) -> FirstRunPermissions.Item? {
            NotchPermissionPage.openRow(choice, focus: focus, reporting: reporting, fullDiskAccess: fda)
        }
        check(open() == nil, "Everything allowed: every row is closed")
        check(open(fda: .notAllowed) == .fullDiskAccess && open(fda: .notAsked) == .fullDiskAccess,
              "Full Disk Access explains itself while it's off")
        check(open(fda: .checking) == nil && open(fda: .notOnThisMac) == nil, "Not while it's unknown or not needed")
        check(open(focus: .calendar, fda: .notAllowed) == .calendar, "A Brief link opens the permission it's about")
        check(open(focus: .fullDiskAccess) == .fullDiskAccess, "Full Disk Access from a link stays open when allowed")
        check(open(reporting: .mail, fda: .notAllowed) == .mail, "macOS not showing its question beats the usual explanation")
        check(open(.chosen(.contacts), focus: .calendar, fda: .notAllowed) == .contacts, "A click wins")
        check(open(.chosen(nil), focus: .calendar, fda: .notAllowed) == nil, "Closing the open row keeps it closed")
        check(NotchPermissionPage.actionTitle(.allow, asking: true) == "Asking…"
              && NotchPermissionPage.actionTitle(.openSettings) == "Open System Settings", "Button words")
        check(NotchPermissionPage.answersInPlace(.calendar, .notAsked) && NotchPermissionPage.answersInPlace(.mail, .notAsked)
              && !NotchPermissionPage.answersInPlace(.fullDiskAccess, .notAsked)
              && !NotchPermissionPage.answersInPlace(.screenRecording, .notAsked)
              && !NotchPermissionPage.answersInPlace(.accessibility, .notAsked),
              "Only a question Harbor can hear the answer to brings the panel straight back")
        check(NotchPermissionPage.comesBack(before: .notAsked, now: .allowed)
              && NotchPermissionPage.comesBack(before: .notAllowed, now: .allowed)
              && !NotchPermissionPage.comesBack(before: .allowed, now: .allowed)
              && !NotchPermissionPage.comesBack(before: .notAsked, now: .notAllowed)
              && !NotchPermissionPage.comesBack(before: .notAllowed, now: .notAllowed),
              "Leaving System Settings brings the panel back only for a new yes")
        check(NotchPermissionPage.next(.fullDiskAccess, .notAllowed).contains(NotchPermissionPage.fullDiskAccessNote)
              && NotchPermissionPage.next(.fullDiskAccess, .notAsked).contains(NotchPermissionPage.fullDiskAccessNote)
              && !NotchPermissionPage.next(.fullDiskAccess, .notAllowed).contains(NotchPermissionPage.relaunchNote)
              && NotchPermissionPage.fullDiskAccessNote.contains("No restart needed"),
              "Full Disk Access says no restart is needed (the live probe), and macOS's offer can wait")
        check(NotchPermissionPage.next(.screenRecording, .notAsked).contains(NotchPermissionPage.relaunchNote)
              && !NotchPermissionPage.next(.calendar, .notAllowed, calendarAddOnly: false).contains(NotchPermissionPage.relaunchNote)
              && !NotchPermissionPage.next(.calendar, .notAllowed, calendarAddOnly: true).contains(NotchPermissionPage.relaunchNote),
              "Only the permissions that can quit Harbor warn about it")
        check(NotchPermissionPage.next(.mail, .notAsked, waiting: true) == FirstRunPermissions.automationWaitingNote
              && NotchPermissionPage.next(.mail, .notAsked, reset: true) == FirstRunPermissions.automationResetNote
              && NotchPermissionPage.next(.calendar, .notAsked, unanswered: true).contains("didn't show"),
              "A question that hasn't landed says so")
        // Quit & Reopen brings the page back once, only soon after the Settings page opened.
        let resume = EphemeralDefaults()
        defer { resume.removePersistentDomain(forName: "harbor.permissionPage.checks") }
        let clicked = Date(timeIntervalSince1970: 1_000_000)
        NotchPermissionPage.noteResume(.fullDiskAccess, defaults: resume, now: clicked)
        check(NotchPermissionPage.takeResume(defaults: resume, now: clicked.addingTimeInterval(60)) == .fullDiskAccess
              && NotchPermissionPage.takeResume(defaults: resume, now: clicked.addingTimeInterval(61)) == nil,
              "The page comes back once")
        NotchPermissionPage.noteResume(.fullDiskAccess, defaults: resume, now: clicked)
        check(NotchPermissionPage.takeResume(defaults: resume, now: clicked.addingTimeInterval(PrivacyRelaunch.paneWindow + 1)) == nil,
              "A stale mark brings back nothing")
        NotchPermissionPage.noteResume(.fullDiskAccess, defaults: resume, now: clicked)
        NotchPermissionPage.clearResume(defaults: resume)
        check(NotchPermissionPage.takeResume(defaults: resume, now: clicked) == nil, "Leaving the page clears the mark")
        check(NotchPermissionPage.stillWaiting(since: clicked, at: clicked.addingTimeInterval(NotchTabMemory.hoverWindow))
              && !NotchPermissionPage.stillWaiting(since: clicked, at: clicked.addingTimeInterval(NotchTabMemory.hoverWindow + 1)),
              "A page set aside lasts as long as the tab memory")
        check(HarborReset.firstRunMarkers.contains(NotchPermissionPage.resumeItemKey)
              && HarborReset.firstRunMarkers.contains(NotchPermissionPage.resumeAtKey), "A reset removes the mark")
        // The panel gets out of the way of what's under it, and not of what's above it.
        let panelLevel = DisplayGeometry.shared.layout.windowLevel
        check(AppDelegate.panelCovers(window: .normal, panel: panelLevel) && AppDelegate.panelCovers(window: .modalPanel, panel: panelLevel)
              && !AppDelegate.panelCovers(window: NSWindow.Level(panelLevel.rawValue + 1), panel: panelLevel),
              "Normal windows and alerts are under the panel; raised dialogs aren't")
        // Mail or Notes open with Automation never decided: point at Harbor's row, not "Open Mail".
        let closed = (kind: "full_disk_access", reason: "Harbor reads Mail while Mail is open. Open Mail, or …")
        let unasked = Permissions.unaskedAutomation(app: "Mail", appRunning: true, automationDecided: false, failure: closed)
        check(unasked.kind == "mail_automation" && unasked.reason.contains("Review next to Mac permissions") && !unasked.reason.contains("Permissions…")
              && unasked.reason.contains("Mail & Notes") && !unasked.reason.contains("Open Mail"),
              "Open but never asked: the Permissions row")
        check(Permissions.unaskedAutomation(app: "Mail", appRunning: false, automationDecided: false, failure: closed) == closed
              && Permissions.unaskedAutomation(app: "Notes", appRunning: true, automationDecided: true, failure: closed) == closed,
              "Closed, or Automation decided: the on-disk reason as before")
        // The Google step: an outage is not a sign-in problem; Gmail unticked is said plainly.
        check(OnboardingGoogleCopy.signInProblem(GoogleAccountModel.serviceDown) == nil
              && OnboardingGoogleCopy.signInProblem("Account connected.") == nil
              && OnboardingGoogleCopy.signInProblem("") == nil, "Outage, success, nothing: no sign-in problem")
        let builtIn = OnboardingGoogleCopy.connectDetail(GoogleStatus(clientSource: "builtin",
                                                                      consentNotice: GoogleConsentCopy.unverified))
        check(builtIn.contains("tester list") && builtIn.contains("isn't verified") && builtIn.contains("7 days")
              && builtIn.contains("reconnect") && builtIn.components(separatedBy: "verified").count == 2,
              "Built-in Google sign-in: tester list, the unverified warning once, and 7 days")
        check(OnboardingGoogleCopy.connectDetail(GoogleStatus(clientSource: "user"))
                == "Opens Google's sign-in page in your browser.", "The person's own Google client: no testing notes")
        let noNotice = OnboardingGoogleCopy.connectDetail(GoogleStatus(clientSource: "builtin"))
        check(noNotice.contains("tester list") && noNotice.contains(GoogleConsentCopy.unverified) && noNotice.contains("7 days"),
              "Built-in, no notice from the service: Harbor's own unverified warning")
        let ownNotice = OnboardingGoogleCopy.connectDetail(GoogleStatus(clientSource: "builtin", consentNotice: "Google says X."))
        check(ownNotice.contains("Google says X.") && !ownNotice.contains(GoogleConsentCopy.unverified)
              && ownNotice.contains("tester list") && ownNotice.contains("7 days"),
              "Built-in with the service's own notice: its words, plus the tester list and 7 days")
        check(OnboardingGoogleCopy.signInProblem("Harbor could not connect Gmail: Gmail read access wasn't granted — on "
                  + "Google's consent screen, tick the box to view your email messages, then try again")
              == GoogleGrantNames.gmailNotGrantedMessage, "Gmail unticked: the tick-box message")

        // Getting to know you, offered by Harbor itself: due by the service's word and
        // shown only in a quiet moment. While setup holds the notch for the model the
        // app waits instead (AppDelegate.considerKnowYouOffer; tests/test_settings_in_notch.py).
        let calm = KnowYouOffer.Moment()
        check(KnowYouOffer.shouldOffer(calm, serviceOffers: true), "Quiet and due: offer it")
        check(!KnowYouOffer.shouldOffer(calm, serviceOffers: false), "Not due (finished, Later recently, twice already): never")
        let busy: [(String, WritableKeyPath<KnowYouOffer.Moment, Bool>)] = [
            ("the first-run window", \.firstRunWindowUp), ("the setup window", \.setupWindowUp),
            ("the setup card", \.setupCardOpen), ("a reply in progress", \.replying),
            ("the flow already open", \.flowOpen), ("an open panel", \.panelInUse),
            ("the notch dismissed to the menu bar", \.dismissedToMenuBar),
            ("Tell Harbor about you chosen this session", \.chosenThisSession),
            ("a completed About you (no more GET /profile)", \.profileComplete),
            ("About you finished or skipped in the onboarding window", \.aboutYouDecidedInWindow),
        ]
        for (name, key) in busy {
            var moment = calm
            moment[keyPath: key] = true
            check(!KnowYouOffer.quiet(moment) && !KnowYouOffer.shouldOffer(moment, serviceOffers: true), "Not over \(name)")
        }

        // Step 1 states.
        check(FirstRunBrain.from(status: nil, downloads: []) == .checking, "No status yet")
        if case .unavailable = FirstRunBrain.from(status: status(available: false), downloads: []) {} else {
            check(false, "Engine that can't run here")
        }
        if case .unavailable = FirstRunBrain.from(status: status(bundled: false), downloads: []) {} else {
            check(false, "External engine sends people to the detailed setup")
        }
        // A macOS too old for the engine also falls back to external mode: the
        // engine's own reason, not "set to use another app".
        check(FirstRunBrain.from(status: status(bundled: false, available: false), downloads: [])
                == .unavailable("Harbor's engine needs macOS 26."), "Unsupported macOS says why")
        check(FirstRunBrain.from(status: status(running: false), downloads: []) == .startingEngine, "Engine not running yet")
        // The person's own oMLX (external mode) before its server answers: connecting,
        // never the "can't set this up" card, however long the first answer takes.
        let connecting = FirstRunBrain.from(status: status(bundled: false, running: false), downloads: [])
        check(connecting == .startingEngine, "External mode, not ready yet, is not unavailable")
        check(connecting.footer(stalled: false) == .working("Getting Harbor ready…"), "Connecting shows a spinner, not a failure")
        check(FirstRunBrain.from(status: status(bundled: false, running: false, available: false), downloads: [])
                == .startingEngine, "A Mac that can't run the built-in engine still connects to its own oMLX")
        if case .unavailable(let why) = FirstRunBrain.from(status: status(bundled: false), downloads: []) {
            check(why.hasPrefix("Your oMLX app is running but doesn't have Gemma 4 E4B"),
                  "A running oMLX without Harbor's model is the stuck case, and says so")
        } else { check(false, "A running oMLX without the model goes to the detailed setup") }
        // Right after Harbor starts their oMLX its server answers before it lists any model: that is
        // still the search, not the stuck case, until the search window has passed.
        let running = status(bundled: false)
        check(running.usesOwnOmlx && running.existingOmlx == nil, "A running oMLX without the model is still their oMLX")
        check(FirstRunBrain.from(status: running, downloads: [], stillLooking: true) == .startingEngine,
              "Inside the search window a running oMLX without the model is still being looked for")
        check(FirstRunBrain.from(status: running, downloads: [], stillLooking: true).footer(stalled: false)
                == .working("Getting Harbor ready…"), "...with a spinner, no failure copy and no Try again")
        check(FirstRunBrain.from(status: status(bundled: false, available: false), downloads: [], stillLooking: true)
                == .startingEngine, "...even on a Mac that can't run the built-in engine")
        if case .unavailable = FirstRunBrain.from(status: running, downloads: [], stillLooking: false) {} else {
            check(false, "Past the search window the stuck case reaches the detailed setup")
        }
        if case .unavailable = FirstRunBrain.from(status: running, downloads: []) {} else {
            check(false, "The window is off by default: the notch's card reads it as before")
        }
        if case .unavailable = FirstRunBrain.from(status: status(available: false), downloads: [], stillLooking: true) {} else {
            check(false, "The window never hides the built-in engine's own failure")
        }
        check(FirstRunBrain.from(status: status(ready: true, bundled: false), downloads: [], stillLooking: true).isReady,
              "Ready wins over the search window")
        check(FirstRunBrain.stillLooking(waited: nil) && FirstRunBrain.stillLooking(waited: 0)
              && FirstRunBrain.stillLooking(waited: FirstRunBrain.connectGrace - 0.1)
              && !FirstRunBrain.stillLooking(waited: FirstRunBrain.connectGrace),
              "The search lasts exactly connectGrace, and starts when it is first seen")
        check(FirstRunBrain.connectGrace >= 30, "A cold oMLX gets a long search before anything is called wrong")
        check(FirstRunBrain.startingTitle(ownOmlx: true) == "Looking for your oMLX…"
              && FirstRunBrain.startingTitle(ownOmlx: false) == "Getting Harbor ready…",
              "Their oMLX is looked for, the built-in engine is started")
        // A model the person's oMLX serves that would replace a choice: one click, never automatic.
        let offered = FirstRunBrain.offered(model: gemma, label: "Gemma 4 E4B")
        check(offered.modelToUse == gemma && offered.footer(stalled: false) == .tryAgain
              && !offered.isArriving && !offered.waitsForDownloadClick && offered.modelToFetch == nil,
              "An offered model waits for its Use click and is never fetched")
        // Connecting to the person's oMLX always reaches a Try again, even with no automatic start.
        check(!FirstRunBrain.startStalled(autoStarted: false, failed: false, ownOmlx: true,
                                          waited: FirstRunBrain.connectGrace - 1),
              "Looking for their oMLX is not stalled inside the grace period")
        check(FirstRunBrain.startStalled(autoStarted: false, failed: false, ownOmlx: true,
                                         waited: FirstRunBrain.connectGrace),
              "Looking for their oMLX past the grace period offers Try again without an automatic start")
        check(!FirstRunBrain.startStalled(autoStarted: true, failed: false, ownOmlx: true, waited: 1)
              && !FirstRunBrain.startStalled(autoStarted: false, failed: true, ownOmlx: true, waited: 1),
              "An early or failed automatic start of their oMLX waits out the search before Try again")
        check(!FirstRunBrain.startStalled(autoStarted: false, failed: false, ownOmlx: false, waited: 600),
              "The built-in engine keeps its own rule: stalled only after Harbor's start or a failure")
        check(FirstRunBrain.startStalled(autoStarted: true, failed: false, ownOmlx: false, waited: 0)
              && FirstRunBrain.startStalled(autoStarted: false, failed: true, ownOmlx: false, waited: 0),
              "An automatic start that left nothing running, or a failure, offers Try again")
        // S1: setup finished, reopened from Permissions…, the person's oMLX off. The wait is
        // still timed so Try again appears and says oMLX isn't running; Harbor never starts it.
        let reopened = FirstRunBrain.whileConnecting(setupDone: true, connecting: true)
        check(!reopened.startsOmlx && reopened.timesGrace, "Finished setup: Try again after the grace, no automatic start")
        check(FirstRunBrain.whileConnecting(setupDone: false, connecting: true) == (true, true)
              && FirstRunBrain.whileConnecting(setupDone: false, connecting: false) == (false, false),
              "Only an unfinished first run starts the person's oMLX by itself")
        check(FirstRunBrain.from(status: status(bundled: false, running: false), downloads: []).footer(
                stalled: FirstRunBrain.startStalled(autoStarted: false, failed: false, ownOmlx: true,
                                                    waited: FirstRunBrain.connectGrace)) == .tryAgain
              && FirstRunBrain.connectingDetail(setupDone: true, stalled: true).hasPrefix("Your oMLX isn't running")
              && !FirstRunBrain.connectingDetail(setupDone: true, stalled: false).contains("isn't running"),
              "Finished setup, oMLX off: Try again and a plain line once the grace has passed")
        check(FirstRunBrain.from(status: status(), downloads: []) == .needsDownload(model: gemma, label: "Gemma 4 E4B", sizeGb: 5.5),
              "Nothing installed: offer the download")
        guard case .downloading(_, _, let fraction, let done, let total, let left) =
                FirstRunBrain.from(status: status(), downloads: [task("downloading")]) else {
            return check(false, "Downloading")
        }
        check(abs(fraction - 2.5 / 5.5) < 0.001 && abs(done - 2.5) < 0.001 && abs(total - 5.5) < 0.001, "Progress in GB")
        check(left == 300, "3 GB at 10 MB/s is five minutes")
        if case .failed = FirstRunBrain.from(status: status(), downloads: [task("failed")]) {} else { check(false, "Failed") }
        if case .failed = FirstRunBrain.from(status: status(), downloads: [task("cancelled")]) {} else { check(false, "Cancelled") }
        check(FirstRunBrain.from(status: status(), downloads: [task("completed")]) == .waitingForEngine(model: gemma, label: "Gemma 4 E4B"),
              "Completed but not listed yet: wait for the engine, never apply")
        check(FirstRunBrain.from(status: status(installed: [gemma]), downloads: []) == .switching(model: gemma, label: "Gemma 4 E4B"),
              "Installed but not in use: switch it on")
        check(FirstRunBrain.from(status: status(ready: true, installed: [gemma], roles: gemma), downloads: []) == .ready(label: "Gemma 4 E4B"),
              "Ready names the model in use")
        check(FirstRunBrain.from(status: status(ready: true), downloads: []).isReady, "Ready wins over everything")

        // Every role on a remote provider (Cloud Everything): Harbor already answers, no download.
        let remote = FirstRunBrain.from(status: status(roles: "claude-sonnet", remoteOnly: true, roleEndpoint: "anthropic"),
                                        downloads: [])
        check(remote == .ready(label: "claude-sonnet") && remote.footer(stalled: false) == .ready
              && remote.modelToFetch == nil, "Remote-only skips the model download")
        check(FirstRunBrain.from(status: status(running: false, remoteOnly: true), downloads: []).isReady,
              "Remote-only answers even with no local engine running")
        check(NotchModelOffer.from(status: status(remoteOnly: true), downloads: []) == .none,
              "Remote-only: the notch offers no download either")

        // Harbor's service that never comes up: after the notch's 3 minutes, Check again.
        check(FirstRunBrain.serviceStartLimit == 180, "The same 3 minutes AppDelegate allows a cold first launch")
        check(!FirstRunBrain.serviceSlow(waited: 179) && FirstRunBrain.serviceSlow(waited: 180), "Slow from 3 minutes")
        check(FirstRunBrain.checking.footer(stalled: false) == .working("Starting Harbor…")
              && FirstRunBrain.checking.footer(stalled: true) == .checkAgain, "The last step's footer offers Check again too")

        // A start that failed says why at once, with Retry: never 3 minutes of Starting Harbor
        // and a Check again that restarts nothing.
        let exited = "Harbor's service stopped while starting (exit status 1). Last log line: ModuleNotFoundError"
        check(!FirstRunBrain.startNeedsClick(failure: nil, waited: 5)
              && FirstRunBrain.startNeedsClick(failure: exited, waited: 5)
              && FirstRunBrain.startNeedsClick(failure: nil, waited: 180),
              "A failed start needs a click at once; a slow one only after 3 minutes")
        check(FirstRunBrain.checking.cardTakesReturn(stalled: FirstRunBrain.startNeedsClick(failure: exited, waited: 5))
              && FirstRunBrain.checking.footer(stalled: FirstRunBrain.startNeedsClick(failure: exited, waited: 5)) == .checkAgain,
              "A failed start: Return is the card's Retry, and the last step's footer offers it too")
        check(FirstRunBrain.startFailure(reason: exited) == exited
              && FirstRunBrain.startFailure(reason: nil) == FirstRunBrain.startFailedFallback
              && FirstRunBrain.startFailure(reason: "") == FirstRunBrain.startFailedFallback,
              "The card's detail is the recorded reason, or a plain line when there is none")
        check(FirstRunBrain.startAgainTitle(failed: true, checking: false) == "Retry"
              && FirstRunBrain.startAgainTitle(failed: false, checking: false) == "Check again"
              && FirstRunBrain.startAgainTitle(failed: true, checking: true) == "Checking…",
              "The button says Retry after a failed start, Check again after a slow one")
        check(FirstRunBrain.slowStartLine(failed: true) == FirstRunBrain.startFailedTitle
              && FirstRunBrain.slowStartLine(failed: false) == "Harbor is slow to start",
              "The last step's footer names a failed start")
        check(FirstRunSetup.heldBackLine(.checkAgain, startFailed: true).contains("Retry")
              && !FirstRunSetup.heldBackLine(.checkAgain, startFailed: true).contains("Check again")
              && FirstRunSetup.heldBackLine(.checkAgain, startFailed: false) == FirstRunSetup.heldBackLine(.checkAgain)
              && FirstRunSetup.heldBackLine(.retry, startFailed: true) == FirstRunSetup.heldBackLine(.retry),
              "Held back after a failed start: the line names Retry, and only for that state")

        // The model is listed but its one test question failed: nothing in the window
        // calls it ready. Done stays (gated on canAnswer alone), so the copy must be honest.
        let didntWork = "That didn't work: The request timed out."
        check(FirstRunBrain.testFailed(result: didntWork, passed: false, testing: false)
              && !FirstRunBrain.testFailed(result: nil, passed: false, testing: false)
              && !FirstRunBrain.testFailed(result: nil, passed: false, testing: true)
              && !FirstRunBrain.testFailed(result: didntWork, passed: false, testing: true)
              && !FirstRunBrain.testFailed(result: "Works — replied in 1.2s.", passed: true, testing: false),
              "A test failed only once it ran, didn't pass and isn't running again")
        let failedCopy = [FirstRunBrain.readyTitle(label: "Gemma 4 E4B", testFailed: true),
                          FirstRunBrain.readyTourDetail(testFailed: true),
                          FirstRunBrain.readyShort(testFailed: true)]
        for line in failedCopy {
            check(!line.contains("is ready") && !line.contains("Harbor can answer now")
                  && !line.lowercased().contains("ready"), "A failed test never reads as ready: \(line)")
        }
        // OnboardingBriefPace.isNewGrant reads these states by name: a rename must fail here.
        check(["\(FirstRunPermissions.State.notAsked)", "\(FirstRunPermissions.State.notAllowed)",
               "\(FirstRunPermissions.State.allowed)", "\(FirstRunPermissions.State.checking)"]
              == ["notAsked", "notAllowed", "allowed", "checking"]
              && OnboardingBriefPace.isNewGrant(before: "\(FirstRunPermissions.State.notAsked)",
                                               after: "\(FirstRunPermissions.State.allowed)"),
              "The Brief's grant rule names the permission states as they are spelled")
        check(failedCopy[0] == "Gemma 4 E4B is set up, but the test failed"
              && failedCopy[1].contains("You can still open Harbor") && failedCopy[1].contains("Welcome step"),
              "A failed test names itself, and says Harbor can still be opened")
        check(FirstRunBrain.readyTitle(label: "Gemma 4 E4B", testFailed: false) == "Gemma 4 E4B is ready"
              && FirstRunBrain.readyTourDetail(testFailed: false) == "Harbor can answer now. Choose Continue to finish setting up."
              && FirstRunBrain.readyShort(testFailed: false) == "Model ready",
              "A test that passed, or hasn't run, keeps the ready copy")

        // A stop is a stop: its words name the card's own button.
        if case .failed(_, _, let message, true) = FirstRunBrain.from(status: status(), downloads: [task("cancelled")]) {
            check(message == FirstRunBrain.stoppedMessage && message.contains("Resume") && !message.contains("Retry"),
                  "Stopped: the message names Resume, the button it sits beside")
        } else { check(false, "Cancelled reads as stopped") }
        if case .failed(_, _, let message, false) = FirstRunBrain.from(status: status(), downloads: [task("failed")]) {
            check(message.contains("Retry") && !message.contains("Resume"), "Failed: the message names Retry")
        } else { check(false, "Failed reads as failed") }
        // 0.5.0: Gemma Harbor is the only download offered, so its failure must say why, beside Retry.
        do {
            let why = "Gemma Harbor isn't available on Hugging Face right now (huggingface.co/Neo-Arid/Gemma-Wisp). "
                + "It may not be published yet."
            let json = #"{"model":"\#(gemma)","state":"failed","progress":0,"downloaded_bytes":0,"total_bytes":0,"#
                + #""bytes_per_second":0,"message":"\#(why)","reason":"not_found"}"#
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            let missing = try! decoder.decode(SetupGuideModel.DownloadTask.self, from: Data(json.utf8))
            check(missing.reason == "not_found", "The failure's reason decodes")
            let brain = FirstRunBrain.from(status: status(), downloads: [missing])
            var shown = false
            if case .failed(gemma, _, why, false) = brain { shown = true }
            check(shown && brain.footer(stalled: false) == .retry,
                  "A repo that can't be fetched: the service's reason, word for word, and Retry")
            check(task("failed").reason == nil, "An older service without a reason still decodes")
            check(["not_found", "gated", "incomplete", "mismatch"].allSatisfy { FirstRunBrain.needsAnotherRoute($0) }
                  && !FirstRunBrain.needsAnotherRoute("offline") && !FirstRunBrain.needsAnotherRoute("no_space")
                  && !FirstRunBrain.needsAnotherRoute(nil),
                  "Failures Retry can't fix also offer the detailed setup; a connection or disk failure is Retry's")
        }
        // 0.5.0: base Gemma is kept, not offered. A first run on a Mac that has it.
        let base = "gemma-4-E4B-it-oQ4e-mtp-base-stand-in"
        check(FirstRunBrain.from(status: status(ready: true, installed: [base], roles: base), downloads: [])
                == .ready(label: base),
              "Base on disk and the code-default roles naming it: ready on base, nothing downloaded")
        let stranded = FirstRunBrain.from(status: status(installed: [base], roles: "MISSING"), downloads: [])
        check(stranded.modelToFetch == gemma && stranded.waitsForDownloadClick,
              "Base on disk, roles on a missing model: Harbor's model is one Download click away, never fetched by itself")

        // The disk warning goes with every click that starts a download.
        check(FirstRunBrain.Footer.download.fetches && FirstRunBrain.Footer.retry.fetches
              && !FirstRunBrain.Footer.tryAgain.fetches && !FirstRunBrain.Footer.ready.fetches
              && !FirstRunBrain.Footer.working("Downloading · 45%").fetches, "Download, Retry, Resume, Download again")
        check(footerOf(status(), [task("cancelled")]).fetches && footerOf(status(), [task("completed")], stalled: true).fetches
              && !footerOf(status(), [task("completed")]).fetches && !footerOf(status(), [task("downloading")]).fetches,
              "Resume and a stuck Download again warn; a download under way or finishing doesn't")

        // Exactly one default action per state: the card's when it waits on a click.
        let returnCases: [(SetupStatus, [SetupGuideModel.DownloadTask], Bool, Bool)] = [
            (status(), [], false, true),
            (status(), [task("failed")], false, true),
            (status(), [task("cancelled")], false, true),
            (status(), [task("completed")], false, false),
            (status(), [task("completed")], true, true),
            (status(installed: [gemma]), [], false, false),
            (status(installed: [gemma]), [], true, true),
            (status(), [task("downloading")], false, false),
            (status(ready: true), [], false, false),
            (status(available: false), [], false, false),
        ]
        for (s, tasks, stalled, card) in returnCases {
            check(FirstRunBrain.from(status: s, downloads: tasks).cardTakesReturn(stalled: stalled) == card,
                  "Return goes to \(card ? "the card" : "Continue") for \(FirstRunBrain.from(status: s, downloads: tasks))")
        }
        check(FirstRunBrain.offered(model: gemma, label: "Gemma 4 E4B").cardTakesReturn(stalled: false),
              "An offered model: Return is its Use button, not Continue")
        check(!FirstRunBrain.checking.cardTakesReturn(stalled: false) && FirstRunBrain.checking.cardTakesReturn(stalled: true),
              "A slow service: Return is Check again, never a skip past the step")
        check(!FirstRunBrain.startingEngine.cardTakesReturn(stalled: false)
              && FirstRunBrain.startingEngine.cardTakesReturn(stalled: true),
              "A start that stalled: Return is the card's Try again, never a skip past the step")

        // Remote-only: step 1 says there is nothing to download, and nothing about a local model.
        let remoteHeading = FirstRunBrain.welcomeSubtitle(remoteOnly: true)
        check(remoteHeading.contains("nothing to download") && !remoteHeading.contains("runs on this Mac")
              && !remoteHeading.contains("download that model"), "Remote-only: no download, no local-model claim")
        check(FirstRunBrain.welcomeSubtitle(remoteOnly: false).contains("download that model once"),
              "A local setup still hears about its one download")

        // Return on step 1 belongs to Download/Retry only while one is waiting.
        check(FirstRunBrain.from(status: status(), downloads: []).waitsForDownloadClick, "Download waits for its click")
        check(FirstRunBrain.from(status: status(), downloads: [task("failed")]).waitsForDownloadClick, "Retry waits for its click")
        for state in ["downloading", "completed"] {
            check(!FirstRunBrain.from(status: status(), downloads: [task(state)]).waitsForDownloadClick, "\(state): Continue")
        }
        check(!FirstRunBrain.from(status: status(ready: true), downloads: []).waitsForDownloadClick, "Ready: Continue")

        // The last step's footer never spins on nothing: each state either shows
        // something under way or offers the click that gets it going.
        func footer(_ s: SetupStatus?, _ tasks: [SetupGuideModel.DownloadTask] = [], failed: Bool = false) -> FirstRunBrain.Footer {
            FirstRunBrain.from(status: s, downloads: tasks).footer(stalled: failed)
        }
        check(footer(nil) == .working("Starting Harbor…"), "Service still starting")
        check(footer(status(running: false)) == .working("Getting Harbor ready…"), "Engine starting")
        check(footer(status(running: false), failed: true) == .tryAgain, "Engine start failed: Try again")
        check(footer(status()) == .download, "Never downloaded: Download")
        check(footer(status(), [task("failed")]) == .retry && footer(status(), [task("cancelled")]) == .retry, "Stopped: Retry")
        check(footer(status(available: false)) == .detailedSetup, "Can't run here: the detailed setup")
        check(footer(status(), [task("downloading")]) == .working("Downloading · 45%"), "Downloading shows progress")
        check(footer(status(), [task("completed")]) == .working("Finishing setup…"), "Finishing")
        check(footer(status(), [task("completed")], failed: true) == .retry, "Never listed by the engine: Download again")
        check(footer(status(installed: [gemma])) == .working("Finishing setup…")
              && footer(status(installed: [gemma]), failed: true) == .tryAgain, "Switching over failed: Try again")
        check(FirstRunBrain.from(status: status(), downloads: [task("completed")]).modelToFetch == gemma, "Download again fetches it")
        let progress = [task("downloading", done: 1e9), task("downloading", done: 2e9)]
            .map { FirstRunBrain.from(status: status(), downloads: [$0]) }
        check(progress[0] != progress[1] && progress[0].stage == progress[1].stage, "Progress is not a new stage")
        check(footer(status(ready: true)) == .ready, "Ready")
        check(FirstRunBrain.from(status: status(), downloads: [task("downloading")]).isArriving
              && FirstRunBrain.from(status: status(), downloads: [task("completed")]).isArriving
              && !FirstRunBrain.from(status: status(), downloads: []).isArriving
              && !FirstRunBrain.from(status: status(), downloads: [task("failed")]).isArriving,
              "\"Keep going while this downloads\" only while it does")
        check(FirstRunBrain.from(status: status(), downloads: [task("failed")]).modelToFetch == gemma
              && FirstRunBrain.from(status: status(), downloads: []).modelToFetch == gemma
              && FirstRunBrain.from(status: status(), downloads: [task("downloading")]).modelToFetch == nil,
              "Download and Retry fetch the recommended model")

        // A Mac nothing fits (under 8 GB, or memory unread): no Download the engine would
        // refuse; the reason, with the detailed setup's other routes.
        let tooSmall = "Harbor's models need a Mac with at least 8 GB of memory, and this one has 4 GB."
        check(FirstRunBrain.from(status: status(fits: false, download: false, warning: tooSmall), downloads: [])
                == .unavailable(tooSmall), "Nothing fits: say why, never Download")
        check(FirstRunBrain.from(status: status(fits: false, download: false, warning: tooSmall), downloads: []).footer(stalled: false)
                == .detailedSetup, "Nothing fits: the footer offers the detailed setup")
        check(FirstRunBrain.from(status: status(fits: true), downloads: []) == .needsDownload(model: gemma, label: "Gemma 4 E4B", sizeGb: 5.5),
              "It fits: Download")
        check(FirstRunBrain.from(status: status(), downloads: []) == .needsDownload(model: gemma, label: "Gemma 4 E4B", sizeGb: 5.5),
              "An older service that never says fits: Download as before")

        // The notch card's model step offers what the window does, in place.
        func offer(_ s: SetupStatus, _ tasks: [SetupGuideModel.DownloadTask] = []) -> NotchModelOffer {
            NotchModelOffer.from(status: s, downloads: tasks)
        }
        check(offer(status()) == .download(.needsDownload(model: gemma, label: "Gemma 4 E4B", sizeGb: 5.5)),
              "Notch: Download in the card, not a window")
        if case .download(.downloading) = offer(status(), [task("downloading")]) {} else { check(false, "Notch: progress in the card") }
        if case .download(.downloading) = offer(status(), [task("pending", done: 0, total: 0, bps: 0)]) {} else {
            check(false, "Notch: a pending transfer shows as starting")
        }
        if case .download(.failed(_, _, _, true)) = offer(status(), [task("cancelled")]) {} else { check(false, "Notch: paused") }
        if case .download(.failed(_, _, _, false)) = offer(status(), [task("failed")]) {} else { check(false, "Notch: failed, Try again") }
        check(offer(status(), [task("completed")]) == .download(.waitingForEngine(model: gemma, label: "Gemma 4 E4B")),
              "Notch: finishing")
        check(offer(status(running: false)) == .startEngineFirst, "Notch: the engine step comes first")
        check(offer(status(bundled: false)) == .elsewhere("Download a model  ⤢"), "Notch: an external oMLX keeps ⤢")
        check(offer(status(download: false, modelAction: "add_local_model")) == .elsewhere("Add a model  ⤢"),
              "Notch: no public download keeps ⤢")
        check(offer(status(download: false)) == .elsewhere("Add a model  ⤢"), "Notch: nothing to fetch keeps ⤢")
        check(offer(status(fits: false, download: false, warning: tooSmall, modelAction: "no_local_fit")) == .noFit(tooSmall),
              "Notch: nothing fits says why")
        check(offer(status(ready: true, installed: [gemma], roles: gemma)) == .none, "Notch: ready has nothing to offer")
        check(NotchModelOffer.progressLine(doneGb: 0, totalGb: 5.5, speed: nil, secondsLeft: nil, stalled: false)
                == "Starting download…", "Notch: starting")
        check(NotchModelOffer.progressLine(doneGb: 2.5, totalGb: 5.5, speed: "10 MB/s", secondsLeft: 300, stalled: false)
                == "2.5 of 5.5 GB · 10 MB/s · about 5 minutes left", "Notch: size, speed and time left")
        check(NotchModelOffer.progressLine(doneGb: 2.5, totalGb: 5.5, speed: "10 MB/s", secondsLeft: 300, stalled: true)
                == "2.5 of 5.5 GB · No progress — check your connection", "Notch: stalled after 30 s")
        check(NotchModelOffer.stoppedDetail(paused: true, engineMessage: "x") == "Resume starts it again."
              && NotchModelOffer.stoppedDetail(paused: false, engineMessage: nil) == "Try again starts it again."
              && NotchModelOffer.stoppedDetail(paused: false, engineMessage: "Disk full.")
                 == "Disk full. Try again starts it again.", "Notch: a stop says what its button does")
        check(NotchModelOffer.listingWait == 30, "Notch: Download again after the same 30 s as the window")

        // Paused and failed downloads are told apart.
        if case .failed(_, _, _, let paused) = FirstRunBrain.from(status: status(), downloads: [task("cancelled")]) {
            check(paused, "Cancelled: Download stopped")
        }
        if case .failed(_, _, _, let paused) = FirstRunBrain.from(status: status(), downloads: [task("failed")]) {
            check(!paused, "Failed: Download failed")
        }
        // Disk space is checked before Download, not discovered part-way.
        check(FirstRunBrain.spaceNeeded(sizeGb: 5.5) == 8, "Gemma needs about 8 GB")
        check(FirstRunBrain.spaceNeeded(sizeGb: 3.9) == 6, "Gemma 4 E2B (8 GB Macs) needs about 6 GB")
        check(FirstRunBrain.spaceNeeded(sizeGb: nil) == 8, "Unknown size: Gemma's")
        check(FirstRunBrain.diskWarning(freeBytes: 7_000_000_000, sizeGb: 3.9) == nil,
              "7 GB free is room for E2B: no warning")
        check(FirstRunBrain.diskWarning(freeBytes: 50_000_000_000, sizeGb: 5.5) == nil, "Plenty of room: nothing")
        check(FirstRunBrain.diskWarning(freeBytes: 6_200_000_000, sizeGb: 5.5)?.hasPrefix("This Mac has 6.2 GB free") == true,
              "Short of room: say so before Download")
        check(FirstRunBrain.diskWarning(freeBytes: nil, sizeGb: 5.5) == nil, "Unknown: nothing")
        // A transfer whose bytes stop moving says so after 30 s.
        var watch = DownloadProgressWatch()
        let t0 = Date(timeIntervalSince1970: 1000)
        check(!watch.stalled(at: t0), "Nothing seen yet")
        watch.observe(doneGb: 1.0, at: t0)
        watch.observe(doneGb: 1.0, at: t0.addingTimeInterval(20))
        check(!watch.stalled(at: t0.addingTimeInterval(25)), "Under 30 s")
        check(watch.stalled(at: t0.addingTimeInterval(31)), "30 s without a byte: No progress")
        watch.observe(doneGb: 1.2, at: t0.addingTimeInterval(32))
        check(!watch.stalled(at: t0.addingTimeInterval(40)), "Moving again")
        // The window opened (or reopened) on a download already frozen: the state never
        // changes again, so the one reading taken at open has to start the clock.
        var frozenAtOpen = DownloadProgressWatch()
        frozenAtOpen.observe(doneGb: 2.2, at: t0)
        check(!frozenAtOpen.stalled(at: t0.addingTimeInterval(10)), "Just opened: not called stalled yet")
        check(frozenAtOpen.stalled(at: t0.addingTimeInterval(31)), "Frozen since the window opened: No progress after 30 s")
        frozenAtOpen.reset()
        check(!frozenAtOpen.stalled(at: t0.addingTimeInterval(120)), "Outside a download the clock is cleared")

        // The window names the model plainly; build details stay in the detailed setup.
        check(FirstRunBrain.plainLabel(realLabel) == "Gemma 4 E4B" && FirstRunBrain.plainLabel("Ling") == "Ling",
              "Plain model name")

        // The tour teaches only shortcuts Harbor really holds, and examples that can work.
        check(FirstRunSetupView.shortcutsLine(ask: true, voice: true) == "⌥ Space to ask  ·  ⌥ ⇧ Space to ask by voice",
              "Both keys: ask, and ask by voice")
        check(!FirstRunSetupView.shortcutsLine(ask: false, voice: true).hasPrefix("⌥ Space to ask")
              && FirstRunSetupView.shortcutsLine(ask: false, voice: true).contains("top of the screen"),
              "Another app owns ⌥Space: point at the top of the screen instead")
        check(!FirstRunSetupView.shortcutsLine(ask: true, voice: false).contains("voice"), "No voice line when it isn't Harbor's")
        for (ask, voice) in [(true, true), (true, false), (false, true), (false, false)] {
            let line = FirstRunSetupView.shortcutsLine(ask: ask, voice: voice)
            check(!line.contains("⌘ ⇧ F") && !line.lowercased().contains("search"), "Smart Search is retired: never taught")
        }
        // The Voice card follows the key too: no ⌥ ⇧ Space when another app owns it.
        let voiceCard = FirstRunSetupView.helpsYourDay.first { $0.title == FirstRunSetupView.voiceTitle }
        check(voiceCard?.line == FirstRunSetupView.voiceLine(registered: true)
              && FirstRunSetupView.voiceLine(registered: true).contains("⌥ ⇧ Space"),
              "Harbor holds the voice key: the Voice card teaches it, as before")
        let voiceWithoutKey = FirstRunSetupView.voiceLine(registered: false)
        check(!voiceWithoutKey.contains("⌥") && !voiceWithoutKey.contains("Space") && voiceWithoutKey.contains("mic"),
              "Another app owns ⌥ ⇧ Space: the Voice card points at the mic instead")
        check(voiceWithoutKey.contains("read its answers aloud"), "Reading aloud doesn't depend on the key")
        for item in FirstRunSetupView.helpsYourDay {
            let shown = FirstRunSetupView.helpLine(title: item.title, line: item.line, voiceKeyRegistered: false)
            check(shown == (item.title == FirstRunSetupView.voiceTitle ? voiceWithoutKey : item.line),
                  "\(item.title): only the Voice card changes with the key")
            check(FirstRunSetupView.helpLine(title: item.title, line: item.line, voiceKeyRegistered: true) == item.line,
                  "\(item.title): unchanged when the key is Harbor's")
            check(!shown.contains("⌥ ⇧ Space"), "\(item.title): no card teaches a voice key Harbor doesn't hold")
        }
        // The live check on the last step: invite, then confirm once ⌥Space really opened Ask.
        check(FirstRunSetupView.shortcutTry(registered: true, pressed: false) == "Try it now: press ⌥ Space."
              && FirstRunSetupView.shortcutTry(registered: true, pressed: true) == "That's it — ⌥ Space works."
              && FirstRunSetupView.shortcutTry(registered: false, pressed: false) == nil
              && FirstRunSetupView.shortcutTry(registered: false, pressed: true) == nil,
              "Try it now, then That's it; nothing when another app owns ⌥Space")
        // Open Harbor when you log in: on only once macOS holds the request; approval explained.
        check(!LaunchAtLogin.isOn(.notRegistered) && !LaunchAtLogin.isOn(.notFound)
              && LaunchAtLogin.isOn(.enabled) && LaunchAtLogin.isOn(.requiresApproval), "The switch follows macOS's status")
        check(LaunchAtLogin.note(.requiresApproval)?.contains("System Settings › General › Login Items") == true
              && LaunchAtLogin.note(.enabled) == nil && LaunchAtLogin.note(.notRegistered) == nil,
              "Waiting for approval says where; otherwise nothing")
        check(LaunchAtLogin.problem(turningOn: true).contains("Login Items")
              && LaunchAtLogin.problem(turningOn: false).contains("Login Items"), "A failure says where to do it by hand")
        check(FirstRunSetupView.tabLines(for: NotchTab.strip(wildcards: [])).map(\.tab) == ["Ask", "Brief", "Day"], "The tabs in the notch's order")
        check(FirstRunSetupView.tabLines(for: NotchTab.strip(wildcards: [.ideate, .study])).map(\.tab)
              == ["Ask", "Brief", "Day", "Ideate", "Study"], "The tour lists the chosen tabs after Day")
        check(FirstRunSetupView.tabCountWord(3) == "three" && FirstRunSetupView.tabCountWord(5) == "five", "The tour counts its tabs in words")
        for style in [SurfaceLayout.Style.notch, .menuBar, .floating] {
            check(FirstRunSetupView.findLine(style).contains("menu bar"), "Every display names the menu bar icon")
        }
        check(FirstRunSetupView.findLine(.notch).contains("notch") && !FirstRunSetupView.findLine(.menuBar).contains("notch"),
              "Only a notch Mac is told about a notch")

        // Contacts' reader asks only when told it may; the app never tells it so.
        check(ContactsReader.shouldRequest(.notDetermined, mayAsk: true), "Undecided and allowed to ask: ask")
        check(!ContactsReader.shouldRequest(.notDetermined, mayAsk: false), "Not allowed to ask: never")
        check(!ContactsReader.shouldRequest(.denied, mayAsk: true) && !ContactsReader.shouldRequest(.authorized, mayAsk: true),
              "Decided: never again")

        // Grant More Access: only what is off, in order, one surface per click.
        check(Permissions.missing(screenRecording: true, accessibility: true, fullDiskAccess: true).isEmpty, "All on: nothing")
        check(Permissions.missing(screenRecording: false, accessibility: true, fullDiskAccess: false) == [.screenRecording, .fullDiskAccess],
              "Only what is still off")
        check(Permissions.surface(granted: true, promptedBefore: false) == .none, "On: no surface at all")
        check(Permissions.surface(granted: false, promptedBefore: false) == .prompt, "First time: the system prompt only")
        check(Permissions.surface(granted: false, promptedBefore: true) == .settings, "After that: the Settings page only")

        // 0.2.2 (found live): the setup window comes back after a macOS question or System
        // Settings, and stays put for anything the person does on their own.
        do {
            let alert = "com.apple.UserNotificationCenter", settings = "com.apple.systempreferences"
            let other = "com.example.editor", harbor = "com.harbor.assistant"
            var w = SetupComesBack()
            check(!w.activated(alert, isHarbor: false, setupUp: true) && w.waiting == .question, "A macOS question comes forward: noted")
            check(w.activated(other, isHarbor: false, setupUp: true) && w.waiting == nil,
                  "Answered, the keyboard went elsewhere: setup comes back in front")
            check(!w.activated(other, isHarbor: false, setupUp: true), "Another app with no question before it: left alone")
            w = SetupComesBack()
            _ = w.activated(alert, isHarbor: false, setupUp: true)
            check(w.activated(harbor, isHarbor: true, setupUp: true) && w.waiting == nil,
                  "Answered and Harbor came forward: the window is put in front too")
            check(!w.activated(harbor, isHarbor: true, setupUp: true), "Harbor coming forward on its own: nothing extra")
            w = SetupComesBack()
            _ = w.activated(alert, isHarbor: false, setupUp: false)
            check(!w.activated(other, isHarbor: false, setupUp: false) && w.waiting == nil, "No setup window: never brought up")
            w = SetupComesBack()
            check(!w.activated(settings, isHarbor: false, setupUp: true) && w.waiting == .settings, "System Settings: noted")
            check(!w.activated(other, isHarbor: false, setupUp: true) && w.waiting == .settings,
                  "Switching from Settings to another app is the person's own move")
            check(!w.activated(alert, isHarbor: false, setupUp: true) && w.waiting == .settings,
                  "A question asked from Settings still waits for Settings")
            check(!w.terminated(other, setupUp: true), "Another app quitting: nothing")
            check(w.terminated(settings, setupUp: true) && w.waiting == nil, "System Settings closed: setup comes back")
            w = SetupComesBack()
            _ = w.activated(settings, isHarbor: false, setupUp: true)
            check(w.activated(harbor, isHarbor: true, setupUp: true), "Back to Harbor from Settings: the window in front")
            check(!w.terminated(settings, setupUp: true), "Settings quitting later: already back, nothing more")
            for app in ["com.apple.UserNotificationCenter", "com.apple.coreservices.uiagent",
                        "com.apple.accessibility.universalAccessAuthWarn"] {
                check(SetupComesBack.questionApps.contains(app), "A macOS question app: \(app)")
            }
        }

        // 0.2.2 (owner screenshot): a Tone or Length row's cards are one height, whatever the
        // width the row gets (the setup window from a 13-inch at Larger Text to a 16-inch, and
        // the notch's narrower page), the font (window or notch) and the answer chosen.
        MainActor.assumeIsolated {
            for (name, options) in [("Tone", KnowYouChips.tones), ("Length", KnowYouChips.details)] {
                for width in stride(from: CGFloat(320), through: 600, by: 40) {
                    for window in [true, false] {
                        var seen: [CGFloat] = []
                        let row = KnowYouChoiceRow(label: name, options: options, selection: .constant(options[0].value),
                                                   font: { size, weight in window ? .system(size: size, weight: weight)
                                                                                  : .harbor(size: size, weight: weight) },
                                                   cardHeights: { seen = $0 })
                            .frame(width: width).environment(\.colorScheme, .dark)
                        let host = NSHostingView(rootView: row)
                        let win = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: width, height: 300),
                                           styleMask: [.borderless], backing: .buffered, defer: false)
                        win.isReleasedWhenClosed = false
                        win.contentView = host
                        win.setContentSize(host.fittingSize)
                        win.orderFrontRegardless()
                        RunLoop.main.run(until: Date().addingTimeInterval(0.15))
                        host.layoutSubtreeIfNeeded()
                        RunLoop.main.run(until: Date().addingTimeInterval(0.05))
                        win.close()
                        check(seen.count == options.count, "\(name) at \(Int(width)) pt: every card measured")
                        let spread = (seen.max() ?? 0) - (seen.min() ?? 0)
                        check(spread < 0.5, "\(name) at \(Int(width)) pt (\(window ? "window" : "notch")): cards one height \(seen)")
                    }
                }
            }
        }

        // The window fits a small display; its footer is never off screen.
        // 2026-12-17: 800 pt where it fits, so each step shows whole on a 13- or 14-inch MacBook.
        check(FirstRunSetup.windowHeight(room: 1000) == 800, "Room to spare: 800 pt")
        check(FirstRunSetup.windowHeight(room: 600) == 560, "A 13-inch at Larger Text: what fits")
        check(FirstRunSetup.windowHeight(room: 840) == 800, "14-inch default with the Dock: the full 800 pt")
        check(FirstRunSetup.width == 800, "800 pt wide")
        // 0.2.2 permissions audit: every row opens its own page by the current anchors, and
        // Notifications opens Harbor's own entry, not the list of every app.
        let expectedDiskAnchor = PrivacyNames.usesFilesAndFolders ? "Privacy_FilesAndFolders" : "Privacy_AllFiles"
        let panes: [FirstRunPermissions.Item: String] = [
            .calendar: "Privacy_Calendars", .reminders: "Privacy_Reminders", .mail: "Privacy_Automation",
            .messages: "Privacy_Automation", .fullDiskAccess: expectedDiskAnchor, .contacts: "Privacy_Contacts",
            .screenRecording: "Privacy_ScreenCapture", .accessibility: "Privacy_Accessibility"]
        for item in FirstRunPermissions.Item.allCases where item != .notifications {
            let pane = FirstRunSetupView.settingsPane(item)
            check(pane.hasPrefix("com.apple.settings.PrivacySecurity.extension?") && pane.hasSuffix(panes[item] ?? "?"),
                  "\(item.rawValue) opens Privacy & Security > \(panes[item] ?? "?"): \(pane)")
            check(NotchPermissionPage.item(forFix: "x-apple.systempreferences:" + pane) == (item == .messages ? .mail : item),
                  "\(item.rawValue)'s page is recognised as its own fix link")
        }
        check(FirstRunSetupView.settingsPane(.notifications).hasPrefix("com.apple.Notifications-Settings.extension?id=")
              && !FirstRunSetupView.settingsPane(.notifications).hasSuffix("="),
              "Notifications opens Harbor's own entry")
        check(!PrivacyRelaunch.isFullDiskAccessPane(FirstRunSetupView.settingsPane(.calendar))
              && PrivacyRelaunch.isFullDiskAccessPane(FirstRunSetupView.settingsPane(.fullDiskAccess)),
              "Only Full Disk Access's page arms its reopen prompt")
        // A meeting with the microphone turned down names the switch; pressing the mic can't ask again.
        check(MeetingModel.microphoneLine(.notDetermined).contains("Press the mic in Ask")
              && MeetingModel.microphoneLine(.denied).contains("Privacy & Security > Microphone")
              && !MeetingModel.microphoneLine(.denied).contains("Press the mic")
              && MeetingModel.microphoneLine(.restricted) == MeetingModel.microphoneLine(.denied),
              "Meet: undecided says press the mic; denied says where the switch is")
        // 13-inch Air: More Space leaves ~1040 pt (800), Larger Text ~560-610 with the Dock.
        check(FirstRunSetup.windowHeight(room: 1040) == 800, "13-inch at More Space: 800 pt")
        check(FirstRunSetup.windowHeight(room: 450) == FirstRunSetup.minimumHeight, "A short screen: the minimum, which fits")
        for room in stride(from: CGFloat(180), through: 1200, by: 10) {
            check(FirstRunSetup.windowHeight(room: room) <= room - 16, "Never taller than the room (\(room))")
        }
        check(FirstRunSetup.windowHeight(room: 100) == FirstRunSetup.floorHeight, "Smaller than any Mac screen: the floor")
        // A System Settings link that doesn't open falls back to the page above it.
        check(Permissions.fallbackPane(for: FirstRunSetupView.settingsPane(.calendar)) == "com.apple.settings.PrivacySecurity.extension"
              && Permissions.fallbackPane(for: "com.apple.settings.PrivacySecurity.extension?Privacy_Microphone")
                  == "com.apple.settings.PrivacySecurity.extension"
              && Permissions.fallbackPane(for: FirstRunSetupView.settingsPane(.notifications))
                  == "com.apple.Notifications-Settings.extension",
              "A link that fails opens Privacy & Security, or Notifications for Harbor's notifications entry")

        // A cold start says how long it has taken, once that is worth saying.
        check(FirstRunBrain.waited(5) == nil && FirstRunBrain.waited(19) == nil, "A few seconds: nothing")
        check(FirstRunBrain.waited(45) == "45 s so far" && FirstRunBrain.waited(150) == "2 min so far", "Then the time")

        // Time left, said the way a person would.
        check(FirstRunBrain.timeLeft(nil) == nil && FirstRunBrain.timeLeft(0) == nil, "Unknown speed says nothing")
        check(FirstRunBrain.timeLeft(30) == "less than a minute left", "Seconds")
        check(FirstRunBrain.timeLeft(70) == "about a minute left", "One minute")
        check(FirstRunBrain.timeLeft(360) == "about 6 minutes left", "Minutes")
        check(FirstRunBrain.timeLeft(5400) == "about 1.5 hours left", "Hours")

        // The picture's label says the gesture this display actually has.
        check(FirstRunSetupView.openHint(.notch) == "Harbor lives here — hover or click", "Notch")
        check(!FirstRunSetupView.openHint(.menuBar).contains("notch") && FirstRunSetupView.openHint(.menuBar).contains("top"),
              "No notch: the top edge")
        // Calendar and Reminders are separate rows that open their own Settings pages.
        check(FirstRunSetupView.settingsPane(.calendar).hasSuffix("Privacy_Calendars")
              && FirstRunSetupView.settingsPane(.reminders).hasSuffix("Privacy_Reminders"), "Each opens its own page")
        // Messages: its own Automation row, so the first send from Ask isn't the
        // moment macOS asks. Mail & Notes keeps its own targets and its own answer.
        check(FirstRunPermissions.Item.allCases == [.calendar, .reminders, .mail, .messages, .contacts,
                                                    .fullDiskAccess, .notifications, .screenRecording, .accessibility],
              "Messages sits after Mail & Notes; Full Disk Access right under Contacts; Screen Recording and Accessibility come last")
        // Full Disk Access's probe is bounded: a stalled disk gives nil (keep the last answer), never a hang.
        // No wall-clock limits (they flake on a busy runner): a probe held on a semaphore can only
        // come back through the deadline.
        final class Box: @unchecked Sendable { var answer: FirstRunPermissions.State?; var calls = 0 }
        func offMain(within seconds: Double, gate: FullDiskAccessProbeGate, box: Box,
                     _ probe: @escaping @Sendable () -> FirstRunPermissions.State) -> FirstRunPermissions.State? {
            let done = DispatchSemaphore(value: 0)
            Task.detached {
                let answer = await FirstRunPermissions.fullDiskAccessStateOffMain(within: seconds, gate: gate) {
                    box.calls += 1
                    return probe()
                }
                box.answer = answer
                done.signal()
            }
            done.wait()
            return box.answer
        }
        let gate = FullDiskAccessProbeGate()
        let quick = Box()
        check(offMain(within: 30, gate: gate, box: quick) { .allowed } == .allowed && !gate.inFlight,
              "A probe that answers in time gives its answer and frees the gate")
        let held = DispatchSemaphore(value: 0)
        let stalled = Box()
        check(offMain(within: 0.2, gate: gate, box: stalled) { held.wait(); return .allowed } == nil && gate.inFlight,
              "A stalled probe gives up at its deadline, and the gate stays held while it runs")
        let skipped = Box()
        check(offMain(within: 30, gate: gate, box: skipped) { .allowed } == nil && skipped.calls == 0,
              "While a probe is stuck, the next refresh starts none: one blocked thread at most")
        held.signal()
        for _ in 0..<500 where gate.inFlight { Thread.sleep(forTimeInterval: 0.01) }
        let after = Box()
        check(!gate.inFlight && offMain(within: 30, gate: gate, box: after) { .notAllowed } == .notAllowed && after.calls == 1,
              "Once the stuck probe returns, probing resumes")
        check(FirstRunPermissions.messagesAutomationTargets == ["com.apple.MobileSMS"], "Messages asks about Messages only")
        check(FirstRunPermissions.automationTargets == ["com.apple.mail", "com.apple.Notes"]
              && Set(FirstRunPermissions.automationTargets).isDisjoint(with: FirstRunPermissions.messagesAutomationTargets),
              "Mail & Notes' targets are unchanged and never include Messages")
        // Asking opens the apps only for a moment: closed again unless the person was handed them.
        // 2026-11-13: after Allow, Harbor closed the Mail it had opened, and the grant's
        // first read then found Mail closed. Mail stays open after a yes; nothing else does.
        check(FirstRunPermissions.staysOpenAfterAsking("com.apple.mail", item: .mail, answer: .allowed)
              && !FirstRunPermissions.staysOpenAfterAsking("com.apple.Notes", item: .mail, answer: .allowed)
              && !FirstRunPermissions.staysOpenAfterAsking("com.apple.mail", item: .mail, answer: .notAllowed)
              && !FirstRunPermissions.staysOpenAfterAsking("com.apple.mail", item: .mail, answer: .notAsked)
              && !FirstRunPermissions.staysOpenAfterAsking("com.apple.MobileSMS", item: .messages, answer: .allowed)
              && !FirstRunPermissions.staysOpenAfterAsking(nil, item: .mail, answer: .allowed),
              "Only Mail stays open after asking, and only after a yes")
        check(FirstRunPermissions.quitsAfterAsking(launchedByHarbor: true, isHidden: true, isActive: false),
              "Opened by Harbor, still hidden and not in use: closed after asking")
        check(!FirstRunPermissions.quitsAfterAsking(launchedByHarbor: false, isHidden: true, isActive: false),
              "Already open before Harbor asked: never closed")
        check(!FirstRunPermissions.quitsAfterAsking(launchedByHarbor: true, isHidden: false, isActive: false)
              && !FirstRunPermissions.quitsAfterAsking(launchedByHarbor: true, isHidden: true, isActive: true),
              "Shown or brought forward while the prompt was up: left open")
        // A closed Mail or Notes (procNotFound) is "can't say": it keeps the last
        // definite answer and never reads as a removed permission.
        let noProc = OSStatus(procNotFound)
        check(FirstRunPermissions.automationRead([noProc, noProc]) == .unknown
              && FirstRunPermissions.automationRead([noErr, noProc]) == .unknown
              && FirstRunPermissions.automationRead([]) == .unknown, "A closed app can't be read")
        // The same tester's Mail & Notes click: the ask went out 1.5 s after Harbor
        // started Mail, before Mail could be asked about. macOS shows nothing then
        // (procNotFound), and the row stayed "Not set" with nothing to say.
        let needsConsent = OSStatus(errAEEventWouldRequireUserConsent), refused = OSStatus(errAEEventNotPermitted)
        check(!FirstRunPermissions.automationReached([noProc, noProc])
              && !FirstRunPermissions.automationReached([needsConsent, noProc])
              && !FirstRunPermissions.automationReached([noProc, noErr])
              && !FirstRunPermissions.automationReached([])
              && !FirstRunPermissions.automationReached([OSStatus(-1712)]),
              "An app that is closed or still starting can't be asked about")
        check(FirstRunPermissions.automationReached([needsConsent, needsConsent])
              && FirstRunPermissions.automationReached([noErr, needsConsent])
              && FirstRunPermissions.automationReached([refused, noErr])
              && FirstRunPermissions.automationReached([noErr]),
              "Any answer macOS can give means the app was reached")
        let couldNotAsk = FirstRunPermissions.automationNotReachedNote(.mail)
        check(couldNotAsk.contains("Open both yourself") && couldNotAsk.contains("click Allow again")
              && FirstRunPermissions.automationNotReachedNote(.messages).contains("Open Messages yourself")
              && !couldNotAsk.contains("Quit"),
              "An ask that reached no app says to open it, not to restart Harbor")
        check(FirstRunPermissions.rowNote(.mail, .notAsked, waiting: false, notReached: true, reset: false) == couldNotAsk
              && FirstRunPermissions.rowNote(.mail, .notAsked, waiting: false, notReached: true, reset: true) == couldNotAsk
              && FirstRunPermissions.rowNote(.mail, .notAsked, waiting: true, notReached: true, reset: false)
                  == FirstRunPermissions.automationWaitingNote
              && FirstRunPermissions.rowNote(.mail, .allowed, waiting: false, notReached: true, reset: false) == nil
              && FirstRunPermissions.rowNote(.mail, .notAllowed, waiting: false, notReached: true, reset: false) == nil
              && FirstRunPermissions.rowNote(.mail, .notAsked, waiting: false, notReached: false, reset: true)
                  == FirstRunPermissions.automationResetNote
              && FirstRunPermissions.rowNote(.reminders, .notAsked, waiting: false, notReached: false, reset: false) == nil,
              "The row says it couldn't ask only while it can still ask, and after any question still up")
        check(NotchPermissionPage.next(.mail, .notAsked, notReached: true) == couldNotAsk
              && NotchPermissionPage.next(.mail, .notAsked, waiting: true, notReached: true)
                  == FirstRunPermissions.automationWaitingNote
              && NotchPermissionPage.next(.mail, .allowed, notReached: true) != couldNotAsk,
              "The notch's permission page says the same")
        check(FirstRunPermissions.automationRead([noErr, noErr]) == .granted
              && FirstRunPermissions.automationRead([noErr]) == .granted, "Every target answering allowed is granted")
        check(FirstRunPermissions.automationRead([noErr, OSStatus(errAEEventNotPermitted)]) == .denied
              && FirstRunPermissions.automationRead([noProc, OSStatus(errAEEventNotPermitted)]) == .denied,
              "A running target refusing (-1743) is denied, closed or not for the other")
        check(FirstRunPermissions.automationRead([noErr, OSStatus(errAEEventWouldRequireUserConsent)]) == .notAsked,
              "A running target with no answer (-1744) is not asked")
        for stored in [FirstRunPermissions.AutomationAnswer.allowed, .denied, .reset, nil] {
            let kept = FirstRunPermissions.resolveAutomation(.unknown, stored: stored)
            check(kept.stored == stored, "procNotFound never changes what is remembered")
        }
        check(FirstRunPermissions.resolveAutomation(.unknown, stored: .allowed).state == .allowed
              && FirstRunPermissions.resolveAutomation(.unknown, stored: .denied).state == .notAllowed
              && FirstRunPermissions.resolveAutomation(.unknown, stored: nil).state == .notAsked
              && FirstRunPermissions.resolveAutomation(.unknown, stored: .reset).state == .notAsked,
              "A closed app shows the last answer, Not set when there was none")
        check(FirstRunPermissions.resolveAutomation(.denied, stored: .allowed) == (.notAllowed, .denied),
              "-1743 flips the remembered answer to denied")
        check(FirstRunPermissions.resolveAutomation(.granted, stored: .denied) == (.allowed, .allowed)
              && FirstRunPermissions.resolveAutomation(.granted, stored: nil) == (.allowed, .allowed),
              "A successful probe flips it to granted")
        check(FirstRunPermissions.resolveAutomation(.notAsked, stored: .allowed) == (.notAsked, .reset)
              && FirstRunPermissions.resolveAutomation(.notAsked, stored: .reset) == (.notAsked, .reset)
              && FirstRunPermissions.resolveAutomation(.notAsked, stored: nil) == (.notAsked, nil),
              "A grant macOS dropped reads Not set and is remembered as reset, so the row can say why")
        // Persisted: survives the window closing and Harbor relaunching (a fresh read of the same defaults).
        // An in-memory store: a UserDefaults suite would leave a .plist in ~/Library/Preferences.
        final class Answers: AutomationAnswerStore {
            var values: [String: Any] = [:]
            func string(forKey defaultName: String) -> String? { values[defaultName] as? String }
            func set(_ value: Any?, forKey defaultName: String) { values[defaultName] = value }
            func removeObject(forKey defaultName: String) { values[defaultName] = nil }
        }
        let suite = Answers()
        check(FirstRunPermissions.recordAutomation(.granted, item: .mail, defaults: suite) == .allowed, "Granted")
        check(FirstRunPermissions.recordAutomation(.unknown, item: .mail, defaults: suite) == .allowed
              && FirstRunPermissions.storedAutomation(.mail, defaults: suite) == .allowed,
              "Mail closed afterwards: still Allowed, still remembered")
        check(FirstRunPermissions.storedAutomation(.messages, defaults: suite) == nil
              && FirstRunPermissions.recordAutomation(.unknown, item: .messages, defaults: suite) == .notAsked,
              "Messages keeps its own answer")
        check(FirstRunPermissions.recordAutomation(.notAsked, item: .mail, defaults: suite) == .notAsked
              && FirstRunPermissions.storedAutomation(.mail, defaults: suite) == .reset,
              "macOS dropping the grant is remembered as reset")
        check(FirstRunPermissions.recordAutomation(.denied, item: .mail, defaults: suite) == .notAllowed
              && FirstRunPermissions.storedAutomation(.mail, defaults: suite) == .denied, "Then refused")
        let before = suite.values
        _ = FirstRunPermissions.recordAutomation(.unknown, item: .mail, defaults: suite)
        check(suite.values.count == before.count && suite.string(forKey: FirstRunPermissions.automationKey(.mail)) == "denied",
              "A read that can't say (Mail closed) never writes, so a poll can't undo an answer just recorded")
        check(FirstRunPermissions.automationKey(.mail).hasPrefix("harbor."),
              "Remembered under harbor.*, so /resetharbor clears it with the other markers")
        check(FirstRunPermissions.label(.messages, .notAsked) == "Not set"
              && FirstRunPermissions.label(.messages, .allowed) == "Allowed"
              && FirstRunPermissions.label(.messages, .notAllowed) == "Denied", "Messages: Not set, Allowed, Denied")
        check(FirstRunSetupView.settingsPane(.messages).hasSuffix("Privacy_Automation"), "Denied Messages opens Automation")
        // No score: every row is optional, and a Mac without that data is not "off".
        check(FirstRunPermissions.summary([.calendar: .notAsked, .reminders: .notAllowed, .mail: .notAsked,
                                           .fullDiskAccess: .notAllowed, .contacts: .allowed, .notifications: .allowed])
              == "All optional · 2 still off", "Counts Calendar, Reminders and Contacts: Mail and Full Disk Access are asked on the last page")
        check(FirstRunPermissions.summary([.calendar: .allowed, .fullDiskAccess: .notOnThisMac]) == "All optional · nothing left off",
              "Nothing left")
        // Contacts and Full Disk Access: no dead end on a Mac with nothing for Full Disk Access to read.
        let everyOther: [FirstRunPermissions.Item: FirstRunPermissions.State] = [
            .calendar: .allowed, .reminders: .allowed, .mail: .allowed, .messages: .allowed, .notifications: .allowed,
            .screenRecording: .allowed, .accessibility: .allowed]
        var noData = everyOther
        noData[.fullDiskAccess] = .notOnThisMac
        noData[.contacts] = .notAsked
        check(!FirstRunPermissions.contactsWaits(noData, messagesReadable: false),
              "Full Disk Access not needed here: Contacts has its own Allow, never After Full Disk Access")
        check(FirstRunPermissions.summary(noData, messagesReadable: false) == "All optional · 1 still off"
              && !FirstRunPermissions.allAnswered(noData, messagesReadable: false),
              "...and Contacts is a setup row, so unasked it is the one still off")
        // Setup asks for three; Full Disk Access and Automation come on the last page, the rest at use.
        check(FirstRunPermissions.Item.setup == [.calendar, .reminders, .contacts],
              "Setup's rows: Calendar, Reminders and Contacts only")
        check(![.fullDiskAccess, .mail, .messages, .notifications, .screenRecording, .accessibility]
                .contains(where: FirstRunPermissions.Item.setup.contains),
              "Setup never asks for Full Disk Access, Automation, Notifications, Screen Recording or Accessibility")
        // Brief and Day's rows for what Setup no longer asks (BriefAccessRows).
        typealias Rows = BriefAccessRows
        func rows(_ edit: (inout Rows.Facts) -> Void) -> Rows.Shown { var f = Rows.Facts(); edit(&f); return Rows.decide(f) }
        check(rows { _ in }.isEmpty, "Nothing known (probe unknown, Automation decided): no rows")
        check(rows { $0.automationUndecided = true }.allowMail
              && rows { $0.automationUndecided = true }.sources == [.mail],
              "Mail Automation undecided, nothing else covering mail: mail is missing")
        check(!rows { $0.automationUndecided = true; $0.gmailCovers = true }.allowMail,
              "Google covers mail: no Mail Automation row")
        check(!rows { $0.automationUndecided = true; $0.outcomes = [.mail: .readable]; $0.probe = .on }.allowMail,
              "The Envelope Index reads: no Mail Automation row")
        check(!rows { $0.automationUndecided = false }.allowMail, "Automation decided (allowed or refused): no row")
        check(!rows { $0.automationUndecided = true; $0.mailInstalled = false }.allowMail, "No Mail on this Mac: no row")
        check(rows { $0.probe = .off; $0.outcomes = [.messages: .refused] }.seeTexts
              && rows { $0.probe = .partial(unreadable: [.messages, .notes]); $0.outcomes = [.messages: .refused, .notes: .refused, .mail: .readable] }.seeTexts,
              "Full Disk Access off, or partial including Messages: See your texts")
        check(!rows { $0.probe = .partial(unreadable: [.notes]); $0.outcomes = [.messages: .readable, .notes: .refused] }.seeTexts
              && !rows { $0.probe = .on; $0.outcomes = [.messages: .readable] }.seeTexts
              && !rows { $0.probe = .unknown }.seeTexts,
              "Messages readable, probe on or unknown: no texts row")
        check(rows { $0.probe = .off; $0.outcomes = [.mail: .refused, .notes: .refused] }.closed == [.mail, .notes]
              && rows { $0.probe = .off; $0.outcomes = [.mail: .refused, .notes: .refused] }.sources == [.mail, .notes],
              "Mail and Notes closed and unreadable: both missing")
        check(rows { $0.probe = .off; $0.outcomes = [.mail: .refused, .notes: .refused]; $0.mailOpen = true }.closed == [.notes]
              && rows { $0.probe = .off; $0.outcomes = [.mail: .refused, .notes: .refused]; $0.mailOpen = true; $0.notesOpen = true }.closed.isEmpty,
              "An open app is read through the app: no row for it")
        check(rows { $0.probe = .off; $0.outcomes = [.mail: .refused, .notes: .refused]; $0.gmailCovers = true }.closed == [.notes],
              "Google covering mail leaves only Notes in the closed-apps row")
        check(rows { $0.probe = .partial(unreadable: [.mail]); $0.outcomes = [.mail: .refused, .notes: .readable, .messages: .readable] }.closed == [.mail]
              && rows { $0.probe = .on }.closed.isEmpty && rows { $0.probe = .unknown }.closed.isEmpty,
              "Only a store the probe says is unreadable; never when on or unknown")
        check(rows { $0.probe = .off; $0.outcomes = [.messages: .refused, .mail: .missing, .notes: .missing] }.closed.isEmpty,
              "A store that isn't on this Mac gets no row")
        check(rows { $0.probe = .off; $0.outcomes = [:] }.seeTexts,
              "Off with no outcomes recorded: treated as every store, so texts still shows")
        // One Finish setup row, never the same source twice, none once onboarding is done.
        let everything = rows { $0.automationUndecided = true; $0.probe = .off; $0.outcomes = [.messages: .refused, .mail: .refused, .notes: .refused] }
        check(everything.sources == [.mail, .texts, .notes], "Mail, texts and notes missing: each counted once")
        let planAll: Set<Rows.Source> = [.calendar, .reminders, .mail, .texts, .contacts]
        let beforeAll = Rows.finishRow(everything, planMissing: planAll, onboardingDone: false)
        check(beforeAll?.sources == [.calendar, .reminders, .mail, .texts, .notes, .contacts] && beforeAll?.count == 6
              && beforeAll?.title == "Finish setup · 6",
              "The probe and the plan both naming mail and texts: one row, six distinct sources, no duplicates")
        check(Set(beforeAll?.sources ?? []).count == beforeAll?.sources.count,
              "Finish setup lists no source twice")
        check(Rows.finishRow(everything, planMissing: planAll, onboardingDone: true) == nil
              && Rows.finishRow(Rows.Shown(), planMissing: [], onboardingDone: false) == nil
              && Rows.finishRow(Rows.Shown(), planMissing: [.reminders], onboardingDone: true) == nil,
              "Onboarding done: no setup row at all; nothing missing: none either")
        check(Rows.finishRow(Rows.Shown(), planMissing: [.mail], onboardingDone: false)?.title == "Finish setup · 1"
              && Rows.finishRow(rows { $0.automationUndecided = true }, planMissing: [.mail], onboardingDone: false)?.count == 1,
              "Mail named by the probe and the plan counts once")
        check(Rows.onboardingDone { $0 == FirstRunSetup.doneKey }
              && Rows.onboardingDone { _ in false }
              && !Rows.onboardingDone { $0 == FirstRunSetup.startedKey },
              "Onboarding is done when finished, or never started (an upgrade); not while started and unfinished")
        // Day: one quiet line after onboarding, only for Calendar or Reminders.
        check(Rows.dayLine(planMissing: [.mail, .texts, .contacts], onboardingDone: true).isEmpty
              && Rows.dayLine(planMissing: [.reminders, .mail], onboardingDone: true) == [.reminders]
              && Rows.dayLine(planMissing: [.calendar, .reminders], onboardingDone: true) == [.calendar, .reminders]
              && Rows.dayLine(planMissing: [.calendar, .reminders], onboardingDone: false).isEmpty,
              "Day keeps a line for Calendar or Reminders after onboarding, none for the rest, and none before (the setup row speaks)")
        // The plan's unread sources become setup sources only when a permission is the reason.
        func unreadSource(_ source: String, _ blocked: String?) -> SourceAccess {
            SourceAccess(source: source, ready: false, state: "unavailable", blocked: blocked)
        }
        check(Rows.missing([unreadSource("email", "mail_automation"), unreadSource("messages", "full_disk_access"),
                            unreadSource("calendar", "calendar_access"), unreadSource("reminders", "reminders_access"),
                            unreadSource("contacts", "contacts_access")])
                == [.mail, .texts, .calendar, .reminders, .contacts]
              && Rows.missing([unreadSource("email", "no_accounts"), unreadSource("email", "google_mail"),
                               unreadSource("messages", nil)]).isEmpty
              && Rows.missing([SourceAccess(source: "calendar", ready: true)]).isEmpty,
              "A permission names the source; no accounts, a Google sign-in or a passing read do not")
        // The Brief is always today: Day's day change leaves it on today, and Day gets its day back.
        MainActor.assumeIsolated {
            var comps = DateComponents(); comps.year = 2026; comps.month = 11; comps.day = 23; comps.hour = 10
            let zone = TimeZone(identifier: "America/Chicago") ?? .current
            var cal = Calendar(identifier: .gregorian); cal.timeZone = zone
            let monday = cal.date(from: comps) ?? Date()
            let tuesday = cal.date(byAdding: .day, value: 1, to: monday) ?? monday
            let model = TodayModel(now: { monday }, timeZoneProvider: { zone }, transport: { _ in throw URLError(.notConnectedToInternet) })
            BriefFollowsToday.forget()
            check(!BriefFollowsToday.pin(model) && model.followsToday, "The Brief on today changes nothing")
            model.selectDate(tuesday)
            check(!model.followsToday && !model.isShowingCurrentDay, "Day moved to another day")
            check(BriefFollowsToday.pin(model) && model.followsToday && model.isShowingCurrentDay && model.day == "2026-11-23",
                  "The Brief opens: the model is back on today, so the Brief shows today")
            check(BriefFollowsToday.restore(model) && !model.followsToday && model.day == "2026-11-24",
                  "Day opens again on the day it had")
            check(!BriefFollowsToday.restore(model), "Nothing left to restore")
            BriefFollowsToday.forget()
        }
        let restUnasked: [FirstRunPermissions.Item: FirstRunPermissions.State] = [
            .calendar: .allowed, .reminders: .allowed, .mail: .allowed, .fullDiskAccess: .allowed,
            .messages: .notAsked, .contacts: .allowed, .notifications: .notAsked,
            .screenRecording: .notAsked, .accessibility: .notAsked]
        check(FirstRunPermissions.summary(restUnasked) == "All optional · nothing left off"
              && FirstRunPermissions.allAnswered(restUnasked, messagesReadable: true),
              "Messages, Notifications and the rest, never asked yet: setup is done")
        noData[.contacts] = .allowed
        check(FirstRunPermissions.allAnswered(noData, messagesReadable: false)
              && FirstRunPermissions.summary(noData, messagesReadable: false) == "All optional · nothing left off",
              "Contacts allowed on its own: the step ticks and nothing is left off")
        var fdaOff = everyOther
        fdaOff[.fullDiskAccess] = .notAllowed
        fdaOff[.contacts] = .notAsked
        check(!FirstRunPermissions.contactsWaits(fdaOff, messagesReadable: false),
              "Contacts is never blocked behind Full Disk Access (macOS 27.4+ per-folder access)")
        check(FirstRunPermissions.summary(fdaOff, messagesReadable: false) == "All optional · 1 still off",
              "Full Disk Access is not a setup row, so off never counts; the unasked Contacts does")
        var fdaOffContactsDone = fdaOff
        fdaOffContactsDone[.contacts] = .allowed
        check(FirstRunPermissions.allAnswered(fdaOffContactsDone, messagesReadable: false)
              && FirstRunPermissions.summary(fdaOffContactsDone, messagesReadable: false) == "All optional · nothing left off",
              "Full Disk Access off never holds the step open")
        var fdaOn = fdaOff
        fdaOn[.fullDiskAccess] = .allowed
        check(!FirstRunPermissions.contactsWaits(fdaOn, messagesReadable: false)
              && !FirstRunPermissions.contactsWaits(fdaOff, messagesReadable: true),
              "Full Disk Access on (even with no Messages), or Messages readable: Contacts is asked on its own")
        check(!FirstRunPermissions.contactsWaits([.contacts: .allowed, .fullDiskAccess: .notAllowed], messagesReadable: false),
              "Contacts already answered never waits")
        check(FirstRunSetupView.settingsPane(.fullDiskAccess) == Permissions.fullDiskAccessPane
              && Permissions.fullDiskAccessPane == PrivacyNames.fullDiskAccessPane,
              "Full Disk Access / Files & Folders opens the version-appropriate Settings page")

        // Screen Recording and Accessibility: rows of their own, asked once, then System Settings.
        check(FirstRunPermissions.promptOnceState(granted: true, promptedBefore: false) == .allowed
              && FirstRunPermissions.promptOnceState(granted: true, promptedBefore: true) == .allowed,
              "Trusted by macOS: Allowed, asked here or not")
        check(FirstRunPermissions.promptOnceState(granted: false, promptedBefore: false) == .notAsked,
              "Never asked: Not set, with Allow")
        check(FirstRunPermissions.promptOnceState(granted: false, promptedBefore: true) == .notAllowed
              && FirstRunPermissions.label(.screenRecording, .notAllowed) == "Needs System Settings"
              && FirstRunPermissions.label(.accessibility, .notAllowed) == "Needs System Settings",
              "Asked and still off: Needs System Settings (macOS asks only once)")
        check(FirstRunPermissions.label(.screenRecording, .notAsked) == "Not set"
              && FirstRunPermissions.label(.accessibility, .allowed) == "Allowed", "Not set and Allowed as elsewhere")
        check([.fullDiskAccess, .screenRecording, .accessibility].allSatisfy(FirstRunPermissions.settingsThroughRequest)
              && ![.calendar, .reminders, .mail, .messages, .contacts, .notifications]
                    .contains(where: FirstRunPermissions.settingsThroughRequest),
              "Open System Settings goes through the row's request only where macOS can't ask again")
        check(FirstRunSetupView.settingsPane(.screenRecording).hasSuffix("Privacy_ScreenCapture")
              && FirstRunSetupView.settingsPane(.accessibility).hasSuffix("Privacy_Accessibility"),
              "Each opens its own page")
        let screenBase = "So Harbor can look at your screen when you ask about it."
        let screenRelaunch = FirstRunPermissions.screenRecordingRelaunchNote
        let screenDenied = FirstRunPermissions.screenRecordingDetail(.notAllowed)
        check(FirstRunPermissions.screenRecordingDetail(.notAsked) == screenBase + " " + screenRelaunch
              && screenDenied.hasSuffix(screenRelaunch) && screenDenied.contains("switch on Harbor")
              && FirstRunPermissions.screenRecordingDetail(.allowed) == screenBase,
              "Screen Recording says it works once Harbor quits and reopens, until it's on")
        check(FirstRunPermissions.screenRecordingRelaunchNote.contains("quits and reopens")
              && FirstRunPermissions.screenRecordingRelaunchNote.contains("picks up right here"),
              "...and that setup picks up here")
        check(FirstRunPermissions.accessibilityDetail(.notAsked) == "So Harbor can read the window you're asking about."
              && FirstRunPermissions.accessibilityDetail(.notAllowed).contains("switch on Harbor")
              && !FirstRunPermissions.accessibilityDetail(.notAllowed).contains("Smart Search"),
              "Accessibility: what it's for, and where to switch it on")
        var extrasOff = everyOther
        extrasOff[.fullDiskAccess] = .allowed
        extrasOff[.contacts] = .allowed
        extrasOff[.screenRecording] = .notAsked
        extrasOff[.accessibility] = .notAllowed
        check(FirstRunPermissions.summary(extrasOff, messagesReadable: true) == "All optional · nothing left off"
              && FirstRunPermissions.allAnswered(extrasOff, messagesReadable: true),
              "Screen Recording and Accessibility sit under More access: never counted, never hold the step open")
        check(FirstRunPermissions.Item.core.allSatisfy { !$0.isExtra }
              && FirstRunPermissions.Item.allCases.filter(\.isExtra) == [.screenRecording, .accessibility],
              "Only Screen Recording and Accessibility are extras")

        // Full Disk Access: a row of its own, on whether Messages, Mail or Notes data
        // really reads (Automation alone only helps while those apps are open).
        let scratch = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        check(FirstRunPermissions.fullDiskAccessState(home: scratch) == .notOnThisMac, "No data yet: nothing needs it")
        let mail = scratch.appendingPathComponent("Library/Mail")
        try! FileManager.default.createDirectory(at: mail.appendingPathComponent("V10"), withIntermediateDirectories: true)
        try! FileManager.default.setAttributes([.posixPermissions: 0], ofItemAtPath: mail.path)
        check(FirstRunPermissions.fullDiskAccessState(home: scratch) == .notAllowed, "Mail data that won't read: not allowed")
        try! FileManager.default.createDirectory(at: scratch.appendingPathComponent("Library/Messages"), withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: scratch.appendingPathComponent("Library/Messages/chat.db").path, contents: Data())
        check(FirstRunPermissions.fullDiskAccessState(home: scratch) == .allowed, "Readable chat.db")
        try! FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: mail.path)
        try! FileManager.default.removeItem(at: scratch.appendingPathComponent("Library/Messages"))
        check(FirstRunPermissions.fullDiskAccessState(home: scratch) == .allowed, "Readable Mail folder")
        try? FileManager.default.removeItem(at: scratch)

        dev8OnboardingChecks()

        // /resetharbor brings all of the above back to a fresh Mac (tests/HarborResetChecks.swift).
        HarborResetChecks.run()
        // The one-time fresh start reuses that clearing (tests/FreshStartChecks.swift).
        FreshStartChecks.run()
        print("PASS: first-run setup — model gate, Move to Applications, readers re-post when the service comes up, show and resume rules, 11 step-1 states, download click, time left, tour hints, readers never ask, ready notification, remote-only, reopen cap, Full Disk Access, Contacts on its own, slow service, one Return per state, open at login")
    }

    /// dev8 (2026-10-29 fresh-install test): the model gate, How to use's download
    /// line, Move to Applications, and the readers that re-post when the service comes up.
    static func dev8OnboardingChecks() {
        // Harbor waits for its model only while setup is under way.
        check(FirstRunSetup.gatesUse(setupUnfinished: true, canAnswer: nil), "Service not answered yet: held")
        check(FirstRunSetup.gatesUse(setupUnfinished: true, canAnswer: false), "Downloading: held")
        check(!FirstRunSetup.gatesUse(setupUnfinished: true, canAnswer: true), "Model ready: open")
        check(!FirstRunSetup.gatesUse(setupUnfinished: false, canAnswer: false),
              "Someone already set up is never held back, even if the model stops answering")
        check(!FirstRunSetup.gatesUse(setupUnfinished: true, canAnswer: false,
                                      brain: .unavailable("No model Harbor can download fits this Mac.")),
              "A Mac that can't get a model at all is never held back: the wait would never end")
        check(FirstRunSetup.gatesUse(setupUnfinished: true, canAnswer: false,
                                     brain: .failed(model: "m", label: "Gemma", message: "Network", paused: false)),
              "A failed download can be retried: still held")

        // How to use's line: only what is known.
        check(FirstRunBrain.progressLine(doneGb: 2.5, totalGb: 5.5, speed: "10 MB/s", secondsLeft: 360)
              == "2.5 of 5.5 GB · 10 MB/s · about 6 minutes left", "Size, speed and time left")
        check(FirstRunBrain.progressLine(doneGb: 0, totalGb: 5.5, speed: nil, secondsLeft: nil) == "0.0 of 5.5 GB",
              "Nothing moving yet: no speed, no guess")
        check(FirstRunSetup.notDownloadingTitle(.download) == "The model hasn't started downloading"
              && FirstRunSetup.notDownloadingTitle(.working("Starting Harbor…")) == "Starting Harbor…",
              "How to use names what the model is doing when it isn't downloading")
        // 0.2.2: How to use is steps: open Harbor (the shortcut first), then each tab in the
        // strip's order, each saying what it does.
        do {
            let steps = FirstRunSetupView.howToSteps(askKeyRegistered: true, voiceKeyRegistered: true, style: .notch,
                                                     strip: NotchTab.strip(wildcards: [.ideate]))
            check(steps.map(\.title) == ["Open Harbor", "Ask", "Brief", "Day", "Ideate"], "Open, then the tabs in order: \(steps.map(\.title))")
            check(steps[0].line.hasPrefix("Press ") && steps[0].line.contains("notch"), "Step 1: the shortcut, then the notch")
            check(steps[1].line.hasPrefix("Type or speak") && steps[1].line.contains("acts"), "Ask: type or speak; it answers and acts")
            let noKey = FirstRunSetupView.howToSteps(askKeyRegistered: false, voiceKeyRegistered: false, style: .menuBar,
                                                     strip: NotchTab.strip(wildcards: []))
            check(!noKey[0].line.contains("Press") && !noKey[0].line.contains("notch") && !noKey[1].line.contains("to talk"),
                  "No key Harbor holds: no key taught; no notch on a Mac without one")
            check(steps.allSatisfy { !$0.line.isEmpty && $0.line.count <= 110 }, "Each step is one short line")
        }
        check(FirstRunSetupView.helpsYourDay.map(\.title).prefix(3) == ["Brief", "Day", "Ask"],
              "What Harbor is for starts with the three tabs")
        check(!FirstRunSetupView.helpsYourDay.contains { $0.line.contains("never leave") },
              "No absolute local claim: a cloud model is the person's choice")

        // Waiting out the download (item 6): a ring on the menu bar icon, a sample tour,
        // and "Harbor is ready" even when the setup window was left behind another app.
        let downloading = FirstRunBrain.downloading(model: gemma, label: "Gemma 4 E4B", fraction: 0.47, doneGb: 2.6,
                                                    totalGb: 5.5, secondsLeft: 300)
        check(FirstRunSetup.menuBarProgress(downloading) == 0.45, "The ring moves in 5% steps")
        check(FirstRunSetup.menuBarProgress(downloading, polling: false) == nil,
              "Setup stopped reading the download: no ring that could stick on a stale reading")
        check(FirstRunSetup.menuBarProgress(.ready(label: "Gemma 4 E4B")) == nil
              && FirstRunSetup.menuBarProgress(.checking) == nil, "No ring when nothing downloads")
        check(FirstRunSetup.menuBarProgressTip(0.45).hasPrefix("Harbor is downloading its model · 45%"), "Tooltip")
        check(FirstRunSetup.notifiesReady(promised: true, windowUp: true, windowMinimized: false,
                                          harborFrontmost: false, onPermissions: false),
              "Setup left behind another app while the model downloads: notify")
        check(!FirstRunSetup.notifiesReady(promised: true, windowUp: true, windowMinimized: false,
                                           harborFrontmost: false, onPermissions: true),
              "On Permissions, System Settings in front is part of setup: no notification")
        check(!FirstRunSetup.notifiesReady(promised: true, windowUp: true, windowMinimized: false,
                                           harborFrontmost: true, onPermissions: false),
              "Looking at setup: no notification")
        check(FirstRunSetup.menuBarProgressTitle(0.45) == "Downloading 45%"
              && FirstRunSetup.menuBarProgressMenuLine(0.45).hasPrefix("Model downloading (45%)"),
              "The menu bar says in words that the model isn't downloaded yet")
        check(!FirstRunSetup.owesFirstBrief(after: .brain) && !FirstRunSetup.owesFirstBrief(after: .permissions)
              && FirstRunSetup.owesFirstBrief(after: .google) && FirstRunSetup.owesFirstBrief(after: .tour),
              "The first Brief is owed once Permissions is behind the person")
        check(OnboardingTour.pages.map(\.tab) == ["Brief", "Day", "Ask"], "The tour follows the notch's tabs")
        // The tour's mockups: invented samples drawn from the notch's own pieces, marked Example.
        check(OnboardingMockups.freeTimeCard.title == "Study for STAT 101 midterm"
              && OnboardingMockups.freeTimeCard.body == "You're free 2\u{2013}3 PM after Lab. I can hold that hour."
              && OnboardingMockups.freeTimeCard.action?.label == "Block 2\u{2013}3 PM?"
              && BriefReady.cardTag(method: OnboardingMockups.freeTimeCard.action?.method ?? "", hasDraft: false) == "FREE TIME",
              "The Brief tour shows the free-time card with its Block button")
        check(OnboardingMockups.mailCard.title == "Reply to Sam about Friday's dinner"
              && BriefReady.cardTag(method: OnboardingMockups.mailCard.action?.method ?? "", hasDraft: true) == "DRAFTED",
              "...and the mail card")
        check(OnboardingMockups.dayRows.map(\.title) == ["Team stand-up", "Lunch with Priya", "Send the budget draft", "Call the dentist"]
              && OnboardingMockups.dayRows.map(\.top) == ["9:30 AM", "12:00 PM", "5:00 PM", "Anytime"]
              && OnboardingMockups.dayRows[2].bottom == "Due",
              "The Day tour's four rows, in the agenda's gutter wording")
        check(OnboardingTour.askQuestion == "What's due this week?"
              && !OnboardingTour.askAnswer.contains("|") && !OnboardingTour.askAnswer.contains("\n"),
              "The Ask tour answers in a plain sentence, never a table")
        check(OnboardingTour.cardMark == "EXAMPLE", "Every mockup says Example")
        // The last page: Finish (2026-12-17, was Get more from Harbor).
        check(OnboardingStep.allCases.last == .access && OnboardingStep.tour.next == .access
              && OnboardingStep.access.next == nil && OnboardingStep.access.title == "Finish",
              "The access page comes after How to use and is last")
        check(OnboardingAccessPage.title == "Almost done"
              && OnboardingAccessPage.order == [.fullDiskAccess, .messagesAutomation, .mailNotesAutomation]
              && Set(OnboardingAccessPage.order) == Set(OnboardingAccessPage.Row.allCases),
              "Full Disk Access first, then Messages, then Mail and Notes automation")
        check(OnboardingAccessPage.order.filter(OnboardingAccessPage.isProminent) == [.fullDiskAccess]
              && OnboardingAccessPage.Row.fullDiskAccess.detail.contains("Mail, Messages and Notes")
              && OnboardingAccessPage.Row.fullDiskAccess.detail.contains("closed")
              && OnboardingAccessPage.openSettingsTitle == "Open System Settings",
              "Full Disk Access is the one prominent row and says it reads closed apps")
        check(OnboardingAccessPage.canFinishWithNothingGranted && OnboardingAccessPage.doneTitle.hasPrefix("Done")
              && !OnboardingAccessPage.order.map(\.title).joined().contains("Screen"),
              "Nothing is required, and Screen Recording is left for first use")
        // The privacy promises on Welcome, word for word: a change here is a change of promise.
        let promises = FirstRunSetupView.welcomePromises(remoteOnly: false)
        check(promises.map(\.title) == ["Stays on your Mac", "The web, only when you ask", "You stay in charge"],
              "Welcome makes three promises")
        check(promises.map(\.line) == [
            "Your mail, calendar and messages stay here. Harbor's AI runs on this Mac.",
            "Only what a question needs, like search words or a town for the weather, "
                + "goes to a site such as DuckDuckGo, Wikipedia or Open-Meteo.",
            "Harbor asks before it sends a message or an email for you."], "Welcome's promises, word for word")
        let remote = FirstRunSetupView.welcomePromises(remoteOnly: true)
        check(remote.first?.title == "Answers from your model"
              && remote.first?.line == "The model you set up isn't on this Mac, so what Harbor reads to answer goes to its provider."
              && !remote.contains { $0.line.contains("stay here") },
              "With a model elsewhere, Welcome never says everything stays on this Mac")
        // 0.2.2 (the owner: "looks a bit weird"): each picture holds about 3 s and crossfades
        // in 0.35-0.5 s, wraps round, pauses on hover and under Reduce Motion, and the tour is
        // one height whichever picture shows, at every width the setup window gives it.
        check((2.5...3.5).contains(OnboardingTour.hold) && (0.35...0.5).contains(OnboardingTour.fade), "Hold about 3 s, fade 0.35-0.5 s")
        check(OnboardingTour.next(0) == 1 && OnboardingTour.next(2) == 0, "Turns wrap round to the first picture")
        check(OnboardingTour.opacity(1, page: 1, leaving: 0) == 1 && OnboardingTour.opacity(0, page: 1, leaving: 0) == 1
              && OnboardingTour.opacity(2, page: 1, leaving: 0) == 0 && OnboardingTour.opacity(0, page: 1, leaving: nil) == 0,
              "Mid-fade the outgoing picture stays drawn under the incoming one, so nothing dims")
        check(OnboardingTour.advances(hovering: false, reduceMotion: false)
              && !OnboardingTour.advances(hovering: true, reduceMotion: false)
              && !OnboardingTour.advances(hovering: false, reduceMotion: true), "Hover and Reduce Motion stop the turning")
        MainActor.assumeIsolated {
            for width in [CGFloat(520), 560, 600] {
                var heights: [CGFloat] = []
                for page in OnboardingTour.pages.indices {
                    let host = NSHostingView(rootView: OnboardingTourView(page: page).frame(width: width)
                        .environment(\.colorScheme, .dark))
                    host.layoutSubtreeIfNeeded()
                    heights.append(host.fittingSize.height)
                }
                check(Set(heights.map { Int($0.rounded()) }).count == 1, "Tour at \(Int(width)) pt: one height on every picture \(heights)")
            }
        }
        check(OnboardingMockups.strip.map(\.title).prefix(3) == ["Ask", "Brief", "Day"], "The pictures draw the real strip")
        check(OnboardingMockups.board.map(\.column) == BriefReady.EmailColumn.allCases, "The board's three columns, in order")
        check(OnboardingMockups.week.count == 7 && OnboardingMockups.week.filter(\.isShown).count == 1, "A week, one day shown")
        check(OnboardingTour.step(0, by: -1) == 0 && OnboardingTour.step(2, by: 1) == 2
              && OnboardingTour.step(2, by: -2) == 0 && OnboardingTour.position(1) == "2 of 3",
              "Back and Next stay on the pages; Start over goes to the first")

        // Change Setup… in the menu bar for two days after setup; the notch keeps a Setup row.
        let finished = Date(timeIntervalSince1970: 1_800_000_000)
        check(FirstRunSetup.offersChangeSetup(finishing: false, doneAt: finished, now: finished.addingTimeInterval(60)),
              "Just set up: Change Setup… is there")
        check(FirstRunSetup.offersChangeSetup(finishing: false, doneAt: finished,
                                              now: finished.addingTimeInterval(2 * 24 * 3600 - 1)), "Still there at 47:59")
        check(!FirstRunSetup.offersChangeSetup(finishing: false, doneAt: finished,
                                               now: finished.addingTimeInterval(2 * 24 * 3600)), "Gone after two days")
        check(!FirstRunSetup.offersChangeSetup(finishing: true, doneAt: finished, now: finished),
              "Never beside Finish Setup…")
        check(!FirstRunSetup.offersChangeSetup(finishing: false, doneAt: nil, now: finished),
              "Set up before the date was kept: not offered")
        check(!FirstRunSetup.offersChangeSetup(finishing: false, doneAt: finished, now: finished.addingTimeInterval(-60)),
              "A clock set back doesn't reopen it")

        // Move to Applications: asked only where a download lands.
        let home = "/Users/sam"
        typealias Place = MoveToApplications.Place
        let places: [(String, Bool, Place)] = [
            ("/Applications/Harbor.app", false, .applications),
            ("/Users/sam/Applications/Harbor.app", false, .applications),
            ("/Users/sam/Downloads/Harbor.app", false, .downloaded),
            ("/Users/sam/Downloads/Harbor-0.5.0/Harbor.app", false, .downloaded),
            ("/Users/sam/Desktop/Harbor.app", false, .downloaded),
            ("/Volumes/Harbor/Harbor.app", false, .diskImage),
            ("/private/var/folders/x/AppTranslocation/ABC/d/Harbor.app", false, .translocated),
            ("/Users/sam/Downloads/Harbor.app", true, .translocated),
            ("/Users/sam/code/harbor/.build/Harbor.app", false, .elsewhere),
        ]
        for (path, translocated, want) in places {
            check(MoveToApplications.place(bundlePath: path, home: home, translocated: translocated) == want, path)
        }
        check(MoveToApplications.place(bundlePath: "/Users/sam/Downloads/Harbor.app", home: "/Users/sam/", translocated: false)
              == .downloaded, "A home with a trailing slash")
        func offers(_ place: Place, declined: Bool = false, app: Bool = true, quarantined: Bool = true,
                    preview: Bool = false) -> Bool {
            MoveToApplications.offers(place: place, declined: declined, isAppBundle: app,
                                      quarantined: quarantined, previewBuild: preview)
        }
        check(offers(.downloaded) && offers(.translocated), "A download in Downloads and macOS's temporary copy are asked")
        check(!offers(.downloaded, declined: true), "Don't ask again holds")
        check(!offers(.applications) && !offers(.elsewhere) && !offers(.downloaded, app: false),
              "Already in Applications, a build folder, or not an app bundle: never asked")
        // Release Auditor, 6c3d68d4: a build in a repo on the Desktop (no quarantine
        // mark) or any preview build is never asked, so a move can't Trash build output
        // or replace the re-signed local install.
        check(!offers(.downloaded, quarantined: false), "Built on this Mac, say in ~/Desktop/Harbor_Project: never asked")
        check(!offers(.downloaded, preview: true) && !offers(.translocated, preview: true)
              && !offers(.diskImage, preview: true), "A preview build: never asked")
        check(offers(.diskImage, quarantined: false), "A disk image with no mark of its own is still asked")
        check(MoveToApplications.offerDetail(place: .diskImage).hasPrefix("Harbor is running from a disk image."),
              "The offer names a disk image")
        check(MoveToApplications.failureDetail("x.", oldHarborTrashed: false).contains("Nothing was removed")
              && !MoveToApplications.failureDetail("x.", oldHarborTrashed: true).contains("Nothing was removed")
              && MoveToApplications.failureDetail("x.", oldHarborTrashed: true).contains("is in the Trash"),
              "A failed move says truthfully whether the old Harbor is in the Trash")
        // A copy that stops part-way leaves no hidden staging copy behind, and says the
        // old Harbor wasn't touched. An unreadable file makes copyItem fail mid-bundle.
        let moveScratch = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-move-\(UUID().uuidString)")
        let source = moveScratch.appendingPathComponent("Downloads/Harbor.app")
        let apps = moveScratch.appendingPathComponent("Applications")
        try! FileManager.default.createDirectory(at: source.appendingPathComponent("Contents/Resources"),
                                                 withIntermediateDirectories: true)
        try! FileManager.default.createDirectory(at: apps, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: source.appendingPathComponent("Contents/Info.plist").path, contents: Data("a".utf8))
        let locked = source.appendingPathComponent("Contents/Resources/locked")
        FileManager.default.createFile(atPath: locked.path, contents: Data("b".utf8))
        try! FileManager.default.setAttributes([.posixPermissions: 0], ofItemAtPath: locked.path)
        var failure: MoveToApplications.MoveFailure?
        do {
            try MoveToApplications.move(from: source, original: source, target: apps.appendingPathComponent("Harbor.app"))
        } catch let error as MoveToApplications.MoveFailure {
            failure = error
        } catch {}
        let leftovers = (try? FileManager.default.contentsOfDirectory(atPath: apps.path)) ?? ["?"]
        check(failure?.oldHarborTrashed == false, "The copy failed before anything was Trashed")
        check(leftovers.isEmpty, "No hidden .Harbor-moving copy is left in Applications: \(leftovers)")
        check(FileManager.default.fileExists(atPath: source.path), "The download is left where it was")
        // The move runs off the main thread (about a gigabyte in tens of thousands of
        // files), under a progress window the caller keeps alive meanwhile. From a
        // background thread it ends the same way, and its failure comes back as it was thrown.
        var failedOffMain: MoveToApplications.MoveFailure?
        do {
            try MoveToApplications.offMainThread({
                try MoveToApplications.move(from: source, original: source, target: apps.appendingPathComponent("Harbor.app"))
            }, wait: { usleep(1_000) })
        } catch let error as MoveToApplications.MoveFailure {
            failedOffMain = error
        } catch {}
        check(failedOffMain?.oldHarborTrashed == false, "Off the main thread the failed copy reports the same thing")
        check(((try? FileManager.default.contentsOfDirectory(atPath: apps.path)) ?? ["?"]).isEmpty
              && FileManager.default.fileExists(atPath: source.path),
              "and leaves no staging copy and the download where it was")
        final class Flag: @unchecked Sendable {
            private let lock = NSLock()
            private var value = false
            func set() { lock.lock(); value = true; lock.unlock() }
            var isSet: Bool { lock.lock(); defer { lock.unlock() }; return value }
        }
        let ranOffMain = Flag()
        let callerWaited = DispatchSemaphore(value: 0)
        var waits = 0
        do {
            try MoveToApplications.offMainThread({
                // Not done before the caller has turned at least once.
                _ = callerWaited.wait(timeout: .now() + 10)
                if !Thread.isMainThread { ranOffMain.set() }
            }, wait: {
                if waits == 0 { callerWaited.signal() }
                waits += 1
                usleep(1_000)
            })
        } catch {
            check(false, "Work that throws nothing must not throw: \(error)")
        }
        check(ranOffMain.isSet, "The move's work runs off the main thread")
        check(waits > 0, "and the caller keeps turning (its window, the Dock icon) until the work is done")
        check(MoveToApplications.progressTitle == "Moving Harbor to Applications…"
              && MoveToApplications.progressDetail.contains("reopens"), "The progress window says what is happening")
        try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: locked.path)
        try? FileManager.default.removeItem(at: moveScratch)

        check(FirstRunSetup.heldBackLine(.retry).contains("Settings › Models")
              && FirstRunSetup.heldBackLine(.checkAgain).contains("Check again")
              && FirstRunSetup.heldBackLine(.working("Downloading · 4%")) == FirstRunSetup.heldBackLine,
              "Held back with the model not on its way: the line names the way out")
        let replace = MoveToApplications.replaceDetail(existing: "0.5.0 (3075)", this: "0.5.0 (3120)")
        check(replace.contains("The one there is 0.5.0 (3075); this one is 0.5.0 (3120).")
              && replace.contains("goes to the Trash") && replace.contains("stay as they are"),
              "Replacing says both versions, the Trash, and that data stays")
        check(MoveToApplications.replaceDetail(existing: nil, this: nil).hasPrefix("Replace it"), "Unknown versions")
        check(MoveToApplications.needsAdmin(NSError(domain: NSCocoaErrorDomain, code: NSFileWriteNoPermissionError))
              && MoveToApplications.needsAdmin(NSError(domain: NSCocoaErrorDomain, code: NSFileWriteUnknownError,
                    userInfo: [NSUnderlyingErrorKey: NSError(domain: NSPOSIXErrorDomain, code: Int(EACCES))]))
              && !MoveToApplications.needsAdmin(NSError(domain: NSCocoaErrorDomain, code: NSFileWriteOutOfSpaceError)),
              "Only a permission refusal reads as needing an administrator")

        // Reminders after macOS's Quit & Reopen: every reading source re-posts when the
        // service comes up, since it keeps their last sync in memory only.
        check(Set(AppDelegate.resyncedWhenReachable).isSuperset(of: [.calendar, .reminders, .mail, .fullDiskAccess]),
              "Calendar, Reminders and the Full Disk Access readers re-post on reconnect")
        check(!AppDelegate.resyncedWhenReachable.contains(where: \.isExtra),
              "Nothing that only sends or looks at the screen")

        // A notification that arrives while a Harbor window is in front is still shown.
        // With no options macOS shows it nowhere, and a due reminder was lost.
        let shown: UNNotificationPresentationOptions = [.banner, .list, .sound]
        // "" is a reminder, "Added a reminder", an unknown-outcome notice and "Harbor is ready".
        for category in ["", Notifications.nudgeCategory, Notifications.nudgeCategoryUndo,
                         Notifications.nudgeCategoryAct, Notifications.nudgeCategoryUndoAct] {
            let options = Notifications.presentationOptions(categoryIdentifier: category)
            check(options == shown && !options.isEmpty,
                  "With Harbor in front, a notification still shows its banner, sound and list entry: '\(category)'")
        }


        // Defaults that start on are said so plainly at first run, with where to turn them off.
        let useLog = FirstRunSetupView.useLogLine
        check(useLog.contains("starts on") && useLog.contains("90 days") && useLog.contains("Turn it off in Settings"),
              "First run: Learn from my use is on, kept 90 days, and where to turn it off")
        let fullAccess = FirstRunSetupView.fullAccessLine
        check(fullAccess.hasPrefix("Harbor asks before acting by default")
              && fullAccess.contains("opt in to Full access")
              && fullAccess.contains("auto-run routine commands and file changes")
              && fullAccess.contains("still asks before it sends mail or messages")
              && fullAccess.contains("Settings \u{203A} Privacy \u{203A} What Harbor may do"),
              "First run: Full access is opt-in, explains what it auto-runs, and says where to turn it on")
        check(FirstRunSetupView.ageLine == "Harbor is for people 18 and over.",
              "First run: the privacy policy link carries the minimum age")
        // Settings › Change engine: "My installed oMLX" only when there is one to run.
        check(!EngineSettingsView.externalChoiceOffered(installed: false, externalRunning: false, onExternal: false),
              "No oMLX app and none answering: the choice would leave Harbor without an engine after a restart")
        check(EngineSettingsView.externalChoiceOffered(installed: true, externalRunning: false, onExternal: false),
              "oMLX is installed: it can be chosen")
        check(EngineSettingsView.externalChoiceOffered(installed: false, externalRunning: true, onExternal: false),
              "An oMLX kept somewhere else but answering can be chosen")
        check(EngineSettingsView.externalChoiceOffered(installed: false, externalRunning: false, onExternal: true),
              "Already on it: the choice is never taken away")
        check(EngineSettingsView.externalChoiceTitle(offered: true) == "My installed oMLX"
              && EngineSettingsView.externalChoiceTitle(offered: false).contains("not found"),
              "Greyed out, the item says why")

        // UpdaterBundlePruner: automatic pruning of .Harbor-backup-*.app and stale .Harbor-staged-*.app
        // bundles, strictly validated with lstat and disposable temp folders only.
        check(UpdaterBundlePruner.shouldPruneOnLaunch(bundlePath: "/Applications/Harbor.app", home: "/Users/sam")
              && UpdaterBundlePruner.shouldPruneOnLaunch(bundlePath: "/Users/sam/Applications/Harbor.app", home: "/Users/sam"),
              "Launch pruning runs for Harbor.app in /Applications or ~/Applications")
        check(!UpdaterBundlePruner.shouldPruneOnLaunch(bundlePath: "/Applications/.Harbor-backup-123.app", home: "/Users/sam")
              && !UpdaterBundlePruner.shouldPruneOnLaunch(bundlePath: "/Users/sam/Downloads/Harbor.app", home: "/Users/sam")
              && !UpdaterBundlePruner.shouldPruneOnLaunch(bundlePath: "/Users/sam/code/Harbor/.build/Harbor.app", home: "/Users/sam")
              && !UpdaterBundlePruner.shouldPruneOnLaunch(bundlePath: "/Applications/Sub/Harbor.app", home: "/Users/sam"),
              "Launch pruning refuses backups, Downloads, build trees, and nested subfolders")
        check(UpdaterBundlePruner.isBackupBundleName(".Harbor-backup-4545581455af768739d3dec7fabb1b06.app")
              && !UpdaterBundlePruner.isBackupBundleName(".Harbor-backup-.app")
              && !UpdaterBundlePruner.isBackupBundleName(".Harbor-backup-a..b.app")
              && !UpdaterBundlePruner.isBackupBundleName("Harbor.app")
              && UpdaterBundlePruner.isStagedBundleName(".Harbor-staged-abc123.app")
              && UpdaterBundlePruner.isStagedBundleName(".Harbor-moving-1234-ABCD.app")
              && !UpdaterBundlePruner.isStagedBundleName(".Harbor-staged-.app"),
              "Backup and staged bundle name matching is strict")

        let pruneScratch = FileManager.default.temporaryDirectory
            .appendingPathComponent("harbor-prune-\(UUID().uuidString)")
        let pruneApps = pruneScratch.appendingPathComponent("Applications")
        let preciousDir = pruneScratch.appendingPathComponent("precious")
        defer { try? FileManager.default.removeItem(at: pruneScratch) }
        try! FileManager.default.createDirectory(at: pruneApps, withIntermediateDirectories: true)
        try! FileManager.default.createDirectory(at: preciousDir, withIntermediateDirectories: true)
        let preciousFile = preciousDir.appendingPathComponent("keep.txt")
        try! Data("keep".utf8).write(to: preciousFile)

        let baseNow = Date(timeIntervalSince1970: 1_700_010_000)
        func makePruneBundle(_ name: String, mtime: Date) -> URL {
            let url = pruneApps.appendingPathComponent(name)
            try! FileManager.default.createDirectory(at: url.appendingPathComponent("Contents"),
                                                     withIntermediateDirectories: true)
            try! FileManager.default.setAttributes([.modificationDate: mtime], ofItemAtPath: url.path)
            return url
        }

        let activeHarbor = makePruneBundle("Harbor.app", mtime: baseNow.addingTimeInterval(-9000))
        let safariApp = makePruneBundle("Safari.app", mtime: baseNow.addingTimeInterval(-9000))
        let fiveBackups = (0..<5).map { i in
            makePruneBundle(".Harbor-backup-000\(i).app", mtime: baseNow.addingTimeInterval(Double(-5000 + i * 60)))
        }
        let staleStaged = makePruneBundle(".Harbor-staged-old.app", mtime: baseNow.addingTimeInterval(-7200))
        let staleMoving = makePruneBundle(".Harbor-moving-old.app", mtime: baseNow.addingTimeInterval(-7200))
        let recentStaged = makePruneBundle(".Harbor-staged-recent.app", mtime: baseNow.addingTimeInterval(-120))
        let excludedStaged = makePruneBundle(".Harbor-staged-active.app", mtime: baseNow.addingTimeInterval(-9000))
        let symBackup = pruneApps.appendingPathComponent(".Harbor-backup-link.app")
        let symStaged = pruneApps.appendingPathComponent(".Harbor-staged-link.app")
        try! FileManager.default.createSymbolicLink(at: symBackup, withDestinationURL: preciousDir)
        try! FileManager.default.createSymbolicLink(at: symStaged, withDestinationURL: preciousDir)
        let regularBackupFile = pruneApps.appendingPathComponent(".Harbor-backup-plain.app")
        try! Data("plain".utf8).write(to: regularBackupFile)

        var pruneLogs: [String] = []
        let pruneReport = UpdaterBundlePruner.prune(
            in: pruneApps,
            excludeNames: [excludedStaged.lastPathComponent],
            now: baseNow,
            environment: [:],
            log: { pruneLogs.append($0) }
        )
        check(pruneReport.keptBackups.map(\.lastPathComponent) == [fiveBackups[4].lastPathComponent],
              "Swift pruner keeps only the 1 newest backup out of 5")
        check(Set(pruneReport.removedBackups.map(\.lastPathComponent))
              == Set(fiveBackups.prefix(4).map(\.lastPathComponent)),
              "Swift pruner removes the 4 older backups")
        check(Set(pruneReport.removedStaged.map(\.lastPathComponent))
              == Set([staleStaged.lastPathComponent, staleMoving.lastPathComponent]),
              "Swift pruner removes stale staged and moving bundles")
        check(pruneReport.skippedStaged.map(\.lastPathComponent) == [recentStaged.lastPathComponent],
              "Swift pruner skips recent staged bundles")
        check(FileManager.default.fileExists(atPath: activeHarbor.path)
              && FileManager.default.fileExists(atPath: safariApp.path)
              && FileManager.default.fileExists(atPath: excludedStaged.path)
              && FileManager.default.fileExists(atPath: regularBackupFile.path)
              && FileManager.default.fileExists(atPath: preciousFile.path)
              && (try? FileManager.default.destinationOfSymbolicLink(atPath: symBackup.path)) != nil
              && (try? FileManager.default.destinationOfSymbolicLink(atPath: symStaged.path)) != nil,
              "Swift pruner never touches Harbor.app, unrelated apps, excluded paths, regular files, or symlinks")

        // Symlinked apps directory itself is refused.
        let symAppsDir = pruneScratch.appendingPathComponent("AppsLink")
        try! FileManager.default.createSymbolicLink(at: symAppsDir, withDestinationURL: pruneApps)
        let symDirReport = UpdaterBundlePruner.prune(
            in: symAppsDir, keepBackups: 0, staleStagedAge: 0, now: baseNow, environment: [:],
            log: { pruneLogs.append($0) }
        )
        check(symDirReport.removedBackups.isEmpty && !symDirReport.errors.isEmpty
              && FileManager.default.fileExists(atPath: fiveBackups[4].path),
              "Swift pruner refuses symlinked Applications directories")

        // Invalid HARBOR_KEEP_APP_BACKUPS logs and defaults safely to 1.
        var badEnvLogs: [String] = []
        check(UpdaterBundlePruner.resolveKeepBackups(environment: ["HARBOR_KEEP_APP_BACKUPS": "nope"],
                                                     log: { badEnvLogs.append($0) }) == 1
              && !badEnvLogs.isEmpty,
              "Invalid HARBOR_KEEP_APP_BACKUPS falls back to 1 with a log message")

        // Audit P1-3: Finish (.access) never shows a premature green checkmark on Steps 1-6,
        // and How to use (.tour) ticks cleanly once visited and moved past.
        check(!FirstRunSetupView.isStepDone(.access, brainReady: true, testFailed: false,
                                            permissionsAllAnswered: true, hasGoogleAccount: true,
                                            knowYouFinished: true, tabsChosen: true,
                                            visitedTour: true, currentStep: .permissions),
              "Step 7 (Finish) never shows a green checkmark early")
        check(!FirstRunSetupView.isStepDone(.tour, brainReady: true, testFailed: false,
                                            permissionsAllAnswered: true, hasGoogleAccount: false,
                                            knowYouFinished: false, tabsChosen: false,
                                            visitedTour: false, currentStep: .access),
              "Step 6 (How to use) does not tick before it has been visited")
        check(FirstRunSetupView.isStepDone(.tour, brainReady: true, testFailed: false,
                                           permissionsAllAnswered: true, hasGoogleAccount: false,
                                           knowYouFinished: false, tabsChosen: false,
                                           visitedTour: true, currentStep: .access),
              "Step 6 (How to use) ticks cleanly once visited and moved past")
        check(!FirstRunSetupView.isStepDone(.tour, brainReady: true, testFailed: false,
                                            permissionsAllAnswered: true, hasGoogleAccount: false,
                                            knowYouFinished: false, tabsChosen: false,
                                            visitedTour: true, currentStep: .tour),
              "Current step shows active gold, not a done checkmark")

        // Audit P0-2: 1-click built-in engine escape hatch offered only when using external oMLX
        // on a Mac where the built-in engine is available.
        check(status(bundled: false, available: true).canSwitchToBuiltInEngine,
              "External oMLX with available built-in engine offers 1-click switch")
        check(!status(bundled: true, available: true).canSwitchToBuiltInEngine,
              "Already on built-in engine does not offer switch")
        check(!status(bundled: false, available: false).canSwitchToBuiltInEngine,
              "External oMLX when built-in engine is unavailable does not offer switch")

        // Audit P0-1: Full Cloud (remote_only) unlocks Harbor with zero local model download.
        let cloudOnlyStatus = status(ready: false, remoteOnly: true)
        check(cloudOnlyStatus.canAnswer, "remote_only == true unlocks Harbor (canAnswer)")
        if case .ready = FirstRunBrain.from(status: cloudOnlyStatus, downloads: []) {} else {
            check(false, "remote_only == true resolves FirstRunBrain to .ready")
        }
    }
}

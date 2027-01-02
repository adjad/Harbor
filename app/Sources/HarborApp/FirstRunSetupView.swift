import AppKit
import ApplicationServices
import Carbon
import Contacts
import CoreGraphics
import EventKit
import ServiceManagement
import SwiftUI
import UserNotifications

// The one window a new user sees on Harbor's first launch, with every setup step
// in it, in order (OnboardingStep): get the model, allow permissions one click
// at a time, connect Google, Getting to know you, and how to use Harbor. The
// model download starts first and keeps going in the background, because it is
// the longest wait; the other steps happen while it runs. Engine, download and
// "use this model" all go through the shared SetupGuideModel, so the notch's
// setup card and the detailed setup window see the same state.

extension Notification.Name {
    /// A click on the notch, the menu bar icon or a shortcut that was held back
    /// while the model downloads (FirstRunSetup.gatesUse): the setup window came
    /// forward instead, and says why.
    static let harborHeldUntilModelReady = Notification.Name("HarborHeldUntilModelReady")
    /// Opens the first-run window again (at the step the person left) while
    /// setup is unfinished: the notch's Continue setup posts it.
    static let harborContinueFirstRun = Notification.Name("HarborContinueFirstRun")
}

/// Whether to show it, and what it takes over from the old first launch.
enum FirstRunSetup {
    static let doneKey = "harbor.firstRun.done"
    /// Set when the window first opens. Quitting before it is closed leaves this
    /// without doneKey, and the next launch opens the window again.
    static let startedKey = "harbor.firstRun.started"
    static let setupGuideShownKey = "harbor.setupGuide.shown"
    static let notchTipShownKey = "harbor.notchTip.shown"
    /// The step on screen, so a quit (or macOS reopening Harbor after Full Disk
    /// Access) comes back to it.
    static let stepKey = "harbor.firstRun.step"
    /// Launches that opened the window again by themselves after the person
    /// closed it early (FirstRunSetup.launchCountsTowardCap).
    static let reopensKey = "harbor.firstRun.reopens"
    /// Harbor ended while the window was up (a quit, a logout, macOS's Quit & Reopen
    /// after Full Disk Access), or System Settings was opened for Full Disk Access.
    /// The next launch opens the window again at its step whatever the cap says,
    /// without counting it, and clears this.
    static let resumeKey = "harbor.firstRun.resumeAtLaunch"
    /// Set when the window's About you step was finished (Done) or explicitly
    /// skipped. Only then does the notch stop offering Getting to know you: being
    /// shown the step, or closing the window before it, doesn't count.
    static let aboutYouDecidedKey = "harbor.firstRun.aboutYouDecided"
    /// After this many, an unfinished setup stops opening at launch and is carried
    /// by the notch's quiet setup cue instead; Continue setup there still opens it.
    static let maxAutomaticReopens = 3

    /// On a Mac that has never run Harbor, and again while setup is unfinished:
    /// always after Harbor ended with the window up (`resumeKey`: a quit, a restart,
    /// macOS's Quit & Reopen after Full Disk Access), and after the person closed
    /// it early up to `maxAutomaticReopens` times. Anyone who finished it, or saw
    /// the old setup card or the notch tip without ever starting this window, is
    /// an existing user and never gets it.
    static func shouldShow(_ flag: (String) -> Bool, reopens: Int = 0) -> Bool {
        guard !flag(doneKey) else { return false }
        if flag(startedKey) { return flag(resumeKey) || reopens < maxAutomaticReopens }
        return !flag(setupGuideShownKey) && !flag(notchTipShownKey)
    }

    /// A launch that opens the window by itself uses up one of the reopens only
    /// when the person had closed it early. Harbor ending under it (`resumeKey`)
    /// is not the person putting setup aside, and a fresh Mac isn't a reopen.
    static func launchCountsTowardCap(_ flag: (String) -> Bool) -> Bool {
        flag(startedKey) && !flag(resumeKey)
    }

    /// How the window went away.
    enum Ending: Equatable {
        /// Done — open Harbor, or one of the last step's prompts.
        case finished
        /// The red button or ⌘W, before finishing.
        case closedEarly
        /// Harbor itself is ending (a quit, a logout, Quit & Reopen): the window
        /// goes with it, or never sees a close at all.
        case appQuit
    }

    /// The explicit finish wins over a quit that happens at the same moment; a
    /// close while Harbor is ending is the quit, never the person.
    static func ending(finishing: Bool, terminating: Bool) -> Ending {
        finishing ? .finished : (terminating ? .appQuit : .closedEarly)
    }

    /// Only the explicit finish ends setup. A ready model no longer does: the
    /// window has steps after the model, and a quit or an early close with Harbor
    /// already able to answer used to throw them away for good.
    static func marksDone(_ ending: Ending) -> Bool { ending == .finished }

    /// Whether the next launch reopens the window at its step without counting
    /// toward the cap (and past it): only when Harbor ended with the window up.
    static func resumesAtNextLaunch(_ ending: Ending) -> Bool { ending == .appQuit }

    /// How long a relaunched Harbor waits for an old copy that is quitting: longer
    /// than that copy's own 20 s bound on stopping its engine.
    static let peerQuitWait: TimeInterval = 25

    /// A second Harbor normally hands over to the running one. It waits for that
    /// one to quit instead (then launches) when the running one said it is
    /// shutting down, or setup expects a relaunch (macOS's Quit & Reopen after
    /// Full Disk Access): handing over to a dying copy leaves nothing running.
    static func waitsForPeerToQuit(resumePending: Bool, peerShuttingDown: Bool) -> Bool {
        resumePending || peerShuttingDown
    }

    /// Before System Settings opens for Full Disk Access during setup: switching
    /// Harbor on there makes macOS offer Quit & Reopen, and that quit (or a kill
    /// that never reaches applicationShouldTerminate) must bring setup back here.
    static func expectRelaunch(_ flag: (String) -> Bool, _ set: (String) -> Void) {
        if isUnfinished(flag) { set(resumeKey) }
    }

    /// The window's size: `idealHeight` tall where it fits, else what the screen has
    /// under the menu bar and above the Dock (less a margin), and never taller than
    /// that room: a 420 pt floor on a short screen (a 13-inch at Larger Text with a big
    /// Dock) put the footer's buttons off the bottom. `floorHeight` is the least it gets.
    /// The steps scroll only when the screen is too short; the footer stays pinned.
    /// 2026-12-17, the owner: bigger, so each step fits without scrolling on a 13- or
    /// 14-inch MacBook (about 840 pt under the menu bar with the Dock showing).
    static let width: CGFloat = 800
    static let idealHeight: CGFloat = 800
    static let minimumHeight: CGFloat = 420
    static let floorHeight: CGFloat = 160
    static func windowHeight(room: CGFloat) -> CGFloat {
        max(floorHeight, min(room - 16, max(minimumHeight, min(idealHeight, room - 40))))
    }

    /// Started and not finished: Continue setup opens this window again.
    static func isUnfinished(_ flag: (String) -> Bool) -> Bool { flag(startedKey) && !flag(doneKey) }

    /// About you was answered or skipped in the window, so the notch never offers
    /// Getting to know you on its own.
    static func aboutYouDecidedInWindow(_ flag: (String) -> Bool) -> Bool { flag(aboutYouDecidedKey) }

    /// Whether the window may act on the model by itself (switch Harbor over to a
    /// downloaded model, run its one test). Only during first-run setup: opened
    /// later from Permissions… or a Brief link, it never touches the model of
    /// someone already set up.
    static func drivesModel(setupDone: Bool) -> Bool { !setupDone }

    /// Harbor can answer: a local model is ready, or every role runs on a remote
    /// provider (/setup/status `remote_only`). SetupStatus holds the rule.
    static func canAnswer(ready: Bool, remoteOnly: Bool) -> Bool {
        SetupStatus.canAnswer(ready: ready, remoteOnly: remoteOnly)
    }

    /// The notch's setup cue after one /setup/status answer, on every launch: while
    /// Harbor can't answer and no first-run window is up, the quiet cue (the `!` and
    /// a one-line row on Ask), never the full card; it goes once Harbor can answer.
    /// An open card is left to the person (it waits for Done or Later).
    /// A Mac that finished setup gets no new cue while its model is only warming
    /// up after launch (`warmingUp`); an unfinished setup is told at once. Pure.
    static func setupCue(_ current: NotchSetupCard, canAnswer: Bool, firstRunWindowUp: Bool,
                         setupFinished: Bool = false, notReadyFor: TimeInterval = 0) -> NotchSetupCard {
        if canAnswer { return current.afterReadiness(true) }
        let current = current.afterReadiness(false)
        guard !firstRunWindowUp, current == .hidden else { return current }
        return warmingUp(setupFinished: setupFinished, notReadyFor: notReadyFor) ? .hidden : .later
    }

    /// How long a Mac that finished setup may be unable to answer before Harbor says
    /// it isn't set up. At every launch Harbor answers a little before its model
    /// does, and that wait is warming up, not a missing model.
    static let warmUpGrace: TimeInterval = 90

    /// A can't-answer reading that is still only warm-up: setup isn't unfinished,
    /// and the reading hasn't lasted `warmUpGrace` (`notReadyFor`: since the first
    /// such answer in a row). Pure.
    static func warmingUp(setupFinished: Bool, notReadyFor: TimeInterval) -> Bool {
        setupFinished && notReadyFor < warmUpGrace
    }

    /// What the menu bar's Finish Setup… is told after one /setup/status answer.
    /// Through warm-up it is not known yet (nil), so the item doesn't flash at
    /// every launch; past it, or during an unfinished setup, it is the answer. Pure.
    static func knownCanAnswer(_ canAnswer: Bool, setupFinished: Bool, notReadyFor: TimeInterval) -> Bool? {
        if canAnswer { return true }
        return warmingUp(setupFinished: setupFinished, notReadyFor: notReadyFor) ? nil : false
    }

    /// Whether the menu bar icon's menu shows Finish Setup…: while setup is under
    /// way (the first-run window is up or was left unfinished, the notch carries a
    /// setup card or cue, or the service says Harbor can't answer yet). Once set up,
    /// the model and engine are changed in Settings › Models instead. `canAnswer`
    /// is nil until the service has answered once, which shows nothing by itself.
    static func menuOffersSetup(canAnswer: Bool?, card: NotchSetupCard, firstRunWindowUp: Bool,
                                unfinished: Bool) -> Bool {
        firstRunWindowUp || unfinished || card.showsOnAsk || canAnswer == false
    }

    /// "Harbor is ready" as a notification once the person isn't looking at setup:
    /// the window closed, finished or minimized, or left behind another app while
    /// they wait out the download (dev8). Never while Harbor is in front, and never
    /// from the Permissions step, where System Settings in front is part of setup.
    static func notifiesReady(promised: Bool, windowUp: Bool, windowMinimized: Bool,
                              harborFrontmost: Bool = true, onPermissions: Bool = false) -> Bool {
        promised && (!windowUp || windowMinimized || (!harborFrontmost && !onPermissions))
    }

    /// The menu bar icon's ring: how far the model download is, in 5% steps so the
    /// icon isn't redrawn for every byte. Nil when nothing is downloading. Pure.
    /// `polling`: setup is still reading the download (SetupGuideModel.isShown; the
    /// download keeps that poll alive after the window closes, until it ends, stalls
    /// or hits its cap). Without it the last reading is stale, so no ring that could
    /// stick (Release Auditor, 98bba9ab).
    static func menuBarProgress(_ brain: FirstRunBrain, polling: Bool = true) -> Double? {
        guard polling, case .downloading(_, _, let fraction, _, _, _) = brain else { return nil }
        return (min(max(fraction, 0), 1) * 20).rounded(.down) / 20
    }

    /// The first Brief is owed once the person is past Permissions (what it reads
    /// is decided), so it is composed the moment the model answers and is there
    /// when Harbor first opens. Before that, a Brief would be made without sources.
    /// Pure.
    static func owesFirstBrief(after step: OnboardingStep) -> Bool {
        step.rawValue > OnboardingStep.permissions.rawValue
    }

    /// The words beside the ring, so the menu bar says plainly Harbor isn't ready. Pure.
    static func menuBarProgressTitle(_ progress: Double) -> String {
        "Downloading \(Int(progress * 100))%"
    }

    /// The right-click menu's setup item while the model downloads. Pure.
    static func menuBarProgressMenuLine(_ progress: Double) -> String {
        "Model downloading (\(Int(progress * 100))%) · Open Setup…"
    }

    /// The icon's tooltip while the ring shows. Pure.
    static func menuBarProgressTip(_ progress: Double) -> String {
        "Harbor is downloading its model · \(Int(progress * 100))%. It lets you know when it's ready."
    }

    /// When setup was first finished: the menu bar's Change Setup… is offered for
    /// `changeSetupWindow` after it.
    static let doneAtKey = "harbor.firstRun.doneAt"
    static let changeSetupWindow: TimeInterval = 2 * 24 * 3600
    static let changeSetupTitle = "Change Setup…"

    /// The menu bar's Change Setup…: for two days after setup was finished, and
    /// never beside Finish Setup… (or the download line). The notch's quick
    /// settings keep a Setup row with no limit. A Harbor set up before this key
    /// existed has no date and isn't offered it. Pure.
    static func offersChangeSetup(finishing: Bool, doneAt: Date?, now: Date) -> Bool {
        guard !finishing, let doneAt else { return false }
        let since = now.timeIntervalSince(doneAt)
        return since >= 0 && since < changeSetupWindow
    }

    /// Harbor's notch, its window and asking all wait for the model while setup is
    /// under way and Harbor can't answer yet (`canAnswer` nil: the service hasn't
    /// said). Setup, Permissions and Settings stay open. Someone already set up is
    /// never held back, even if their model later stops answering. Nor is anyone
    /// whose Mac can't get a model at all (`brain` .unavailable): waiting would
    /// never end, so Harbor opens and its notch says it isn't set up. Pure.
    static func gatesUse(setupUnfinished: Bool, canAnswer: Bool?, brain: FirstRunBrain? = nil) -> Bool {
        if case .unavailable = brain { return false }
        return setupUnfinished && canAnswer != true
    }

    /// Under the download on How to use, and on its Close for now button.
    static let whileDownloading = "Harbor opens once this finishes. Meanwhile you can set up the rest, "
        + "or close this window. Harbor lets you know when it's ready."
    static let closeForNowHelp = "The download keeps going. Harbor lets you know when it's ready, "
        + "and setup picks up here."

    /// Said at the top of the window when a click on the notch, the menu bar
    /// icon or a shortcut brought it forward instead of opening Harbor.
    static let heldBackLine = "Harbor opens once its model has finished downloading. Until then, setup is here."

    /// The same line when the model isn't on its way, naming the way out, so a
    /// download that keeps failing (or a service that won't answer) never leaves
    /// a closed Harbor with no next step. Pure.
    static func heldBackLine(_ footer: FirstRunBrain.Footer, startFailed: Bool = false) -> String {
        switch footer {
        case .retry, .download:
            return "Harbor opens once its model is ready, and the download isn't running. Choose Model above to start "
                + "it again, or use another app's model in Settings › Models."
        case .tryAgain, .detailedSetup:
            return "Harbor opens once its model is ready. On the Welcome step, try again or open the detailed setup "
                + "to use another app's model."
        case .checkAgain:
            // `startFailed`: Harbor's own start stopped, and the Model step says why.
            return startFailed
                ? "Harbor couldn't start, so it can't open yet. The Welcome step says why; choose Retry there."
                : "Harbor is slow to start, so it can't open yet. On the Welcome step, choose Check again, "
                    + "or quit and reopen Harbor."
        case .ready, .working:
            return heldBackLine
        }
    }

    /// How long that line stays.
    static let heldBackShownFor: TimeInterval = 12

    /// The card's title on How to use when nothing is downloading right now.
    static func notDownloadingTitle(_ footer: FirstRunBrain.Footer) -> String {
        switch footer {
        case .ready: return "The model is ready"
        case .download: return "The model hasn't started downloading"
        case .retry: return "The download stopped"
        case .working(let text): return text
        case .tryAgain, .detailedSetup, .checkAgain: return "The model isn't ready yet"
        }
    }

    /// The old first launch showed a tip before Harbor could answer and opened the
    /// setup card. This window does both, in order, so mark them as handled.
    static func takeOverLaunchPrompts(_ set: (String) -> Void) {
        for key in [startedKey, setupGuideShownKey, notchTipShownKey] { set(key) }
    }
}

/// When Harbor offers Getting to know you on its own. The service decides whether
/// it is due (GET /profile status.offer: never finished, no recent Later, at most
/// twice); this decides whether now is a moment to show it. Someone set up by
/// the onboarding window answered (or skipped) it there, so the notch holds it
/// back, apart from one later offer a few days after a skip (KnowYouSecondOffer,
/// still only while the service says it's due); /about and Memory › About you remain.
enum KnowYouOffer {
    struct Moment: Equatable {
        var firstRunWindowUp = false
        var setupWindowUp = false
        var setupCardOpen = false
        var replying = false
        var flowOpen = false
        /// Open, or held open by typed text or a pin, or showing Search.
        var panelInUse = false
        var dismissedToMenuBar = false
        /// The person chose Tell Harbor about you this session: never offer it again.
        var chosenThisSession = false
        /// The service said About you is complete: no more checks this session.
        var profileComplete = false
        /// Answered or skipped as the onboarding window's About you step.
        var aboutYouDecidedInWindow = false
    }

    /// Nothing else on screen and nothing the person is doing. Checked before
    /// asking the service, and again with its answer.
    static func quiet(_ m: Moment) -> Bool {
        !(m.firstRunWindowUp || m.setupWindowUp || m.setupCardOpen || m.replying || m.flowOpen
          || m.panelInUse || m.dismissedToMenuBar || m.chosenThisSession || m.profileComplete
          || m.aboutYouDecidedInWindow)
    }

    static func shouldOffer(_ m: Moment, serviceOffers: Bool) -> Bool { serviceOffers && quiet(m) }
}

/// Step 1's state, from the setup status and the engine's downloads. Pure, so it
/// can be checked without a service.
enum FirstRunBrain: Equatable {
    case checking
    case unavailable(String)
    case startingEngine
    case needsDownload(model: String, label: String, sizeGb: Double?)
    case downloading(model: String, label: String, fraction: Double, doneGb: Double, totalGb: Double, secondsLeft: Int?)
    /// `paused`: cancelled by the person, not failed.
    case failed(model: String, label: String, message: String, paused: Bool)
    /// The download finished but the engine doesn't list the model yet: wait,
    /// never apply. Lasting long means its files are missing (Download again).
    case waitingForEngine(model: String, label: String)
    /// Installed and not in use yet: switch Harbor over to it.
    case switching(model: String, label: String)
    /// The person's own oMLX serves a model, but switching to it would replace their
    /// choice (or it isn't the recommended one): one click, never automatic.
    case offered(model: String, label: String)
    case ready(label: String)

    var isReady: Bool { if case .ready = self { return true } else { return false } }

    /// The model a "Switch"/"Use" click applies.
    var modelToUse: String? {
        switch self {
        case .switching(let model, _), .offered(let model, _): return model
        default: return nil
        }
    }

    /// Step 1 is waiting on the person's one click: Download, or Retry after a stop.
    var waitsForDownloadClick: Bool {
        switch self {
        case .needsDownload, .failed: return true
        default: return false
        }
    }

    /// The model a Download or Retry click fetches.
    var modelToFetch: String? {
        switch self {
        case .needsDownload(let model, _, _), .failed(let model, _, _, _), .waitingForEngine(let model, _): return model
        default: return nil
        }
    }

    /// The state without its numbers: a download's progress is not a new stage.
    var stage: Int {
        switch self {
        case .checking: return 0
        case .unavailable: return 1
        case .startingEngine: return 2
        case .needsDownload: return 3
        case .downloading: return 4
        case .failed: return 5
        case .waitingForEngine: return 6
        case .switching: return 7
        case .ready: return 8
        case .offered: return 9
        }
    }

    /// The model is on its way with nothing more to click, so the person can move on.
    var isArriving: Bool {
        switch self {
        case .downloading, .waitingForEngine, .switching: return true
        default: return false
        }
    }

    /// What the last step's footer says about the model, and the one thing it
    /// offers when the model isn't on its way. A spinner only while something is
    /// really happening, so the step never waits on nothing.
    enum Footer: Equatable {
        case ready
        case working(String)
        case download
        case retry
        case tryAgain
        case detailedSetup
        /// Harbor's service hasn't answered for longer than a slow first launch takes.
        case checkAgain

        /// A click here starts a download, so the disk-space warning belongs beside it.
        var fetches: Bool { self == .download || self == .retry }
    }

    /// `stalled`: the step Harbor takes by itself here stopped and needs a click (the
    /// service or the engine didn't start, switching to the model failed, or a
    /// finished download never showed up in the engine).
    func footer(stalled: Bool) -> Footer {
        switch self {
        case .ready: return .ready
        case .checking: return stalled ? .checkAgain : .working("Starting Harbor…")
        case .startingEngine: return stalled ? .tryAgain : .working("Getting Harbor ready…")
        case .downloading(_, _, let fraction, _, _, _): return .working("Downloading · \(Int(fraction * 100))%")
        case .switching: return stalled ? .tryAgain : .working("Finishing setup…")
        case .waitingForEngine: return stalled ? .retry : .working("Finishing setup…")
        case .needsDownload: return .download
        case .failed: return .retry
        case .unavailable: return .detailedSetup
        case .offered: return .tryAgain
        }
    }

    /// Return belongs to the card's button while the card waits on a click
    /// (Download, Retry, Use, or a stuck Check again / Try again / Download again),
    /// and to the footer's Continue otherwise: exactly one default action per state.
    func cardTakesReturn(stalled: Bool) -> Bool {
        switch self {
        case .needsDownload, .failed, .offered: return true
        case .checking, .startingEngine, .switching, .waitingForEngine: return stalled
        default: return false
        }
    }

    /// Step 1's heading line. A setup that already answers with a remote model has
    /// nothing to download, so it isn't told about one (or that the model is local).
    static func welcomeSubtitle(remoteOnly: Bool) -> String {
        remoteOnly
            ? "Harbor already answers with the model you set up, so there's nothing to download here."
            : "A quiet helper for your day. Harbor runs its own AI model right here on this Mac, "
                + "so first it needs to download that model once."
    }

    /// `stillLooking`: the person's own oMLX is still inside its search window
    /// (`connectGrace`). Its server often answers before it has listed any model, so a
    /// running oMLX with no Harbor model yet is still being looked for, not stuck. Off by
    /// default, so the notch's setup card keeps its own reading.
    static func from(status: SetupStatus?, downloads: [SetupGuideModel.DownloadTask],
                     stillLooking: Bool = false) -> FirstRunBrain {
        guard let status else { return .checking }
        if status.ready {
            let model = status.roles.first(where: { $0.endpoint == "local" })?.model ?? status.models.recommended
            let label = status.models.installed.first(where: { $0.id == model })?.label ?? model
            return .ready(label: plainLabel(label))
        }
        // Every role on a remote provider: Harbor already answers, so nothing to download.
        if status.canAnswer {
            return .ready(label: plainLabel(status.roles.first?.model ?? "Your model"))
        }
        // The oMLX app this Mac already has (a fresh install picks it when oMLX.app is
        // installed). Until its server answers it is connecting, never a failure: it may
        // be starting or loading the model. Only a running oMLX without the model is stuck.
        switch status.existingOmlx {
        case .connecting: return .startingEngine
        case .serving(let model, let label): return .switching(model: model, label: plainLabel(label))
        case .offering(let model, let label): return .offered(model: model, label: plainLabel(label))
        case nil: break
        }
        if stillLooking, status.usesOwnOmlx { return .startingEngine }
        // The engine's own reason first: a Mac whose macOS is too old for it also
        // falls back to external mode, and "set to use another app" would be untrue.
        if let engine = status.bundledEngine, !engine.available {
            return .unavailable(engine.unavailableReason ?? "Harbor can't run its AI model on this Mac.")
        }
        guard status.omlx.bundled == true else {
            if status.omlx.installed, status.omlx.running {
                let wanted = plainLabel(status.models.recommendedLabel ?? status.models.recommended)
                return .unavailable("Your oMLX app is running but doesn't have \(wanted) or another of Harbor's models. "
                                    + "Use the detailed setup to pick one of its models.")
            }
            return .unavailable("Harbor is set to use another app for its model. Use the detailed setup to finish.")
        }
        // No model Harbor can download fits this Mac's memory (or it couldn't be
        // read): the engine would refuse to load one, so offer no Download.
        if status.models.fits == false, status.models.installed.isEmpty, status.models.download == nil {
            return .unavailable(status.models.warning ?? "No model Harbor can download fits this Mac.")
        }
        if !status.omlx.running { return .startingEngine }
        let model = status.models.download?.model ?? status.models.recommended
        let label = plainLabel(status.models.download?.label ?? status.models.recommendedLabel ?? model)
        if status.models.installed.contains(where: { $0.id == model }) {
            return .switching(model: model, label: label)
        }
        if let task = downloads.first(where: { $0.model == model }) {
            switch task.state {
            case "pending", "downloading":
                let total = task.totalBytes > 0 ? task.totalBytes : (status.models.download?.sizeGb ?? 0) * 1e9
                let fraction = total > 0 ? min(1, task.downloadedBytes / total) : task.progress / 100
                let left = task.bytesPerSecond > 0 && total > task.downloadedBytes
                    ? Int((total - task.downloadedBytes) / task.bytesPerSecond) : nil
                return .downloading(model: model, label: label, fraction: fraction,
                                    doneGb: task.downloadedBytes / 1e9, totalGb: total / 1e9, secondsLeft: left)
            case "completed":
                return .waitingForEngine(model: model, label: label)
            default:
                // The words name the card's own button: Resume after a Stop, Retry after a failure.
                let paused = task.state == "cancelled"
                return .failed(model: model, label: label,
                               message: paused ? stoppedMessage : (task.message ?? "Choose Retry to try again."),
                               paused: paused)
            }
        }
        return .needsDownload(model: model, label: label, sizeGb: status.models.download?.sizeGb)
    }

    /// A failed download whose fix may lie outside Harbor (not on Hugging Face yet, needs a
    /// sign-in, files missing or not the tested ones): first run also offers the detailed
    /// setup, which links the model's page and gives the Terminal command.
    static func needsAnotherRoute(_ reason: String?) -> Bool {
        ["not_found", "gated", "incomplete", "mismatch"].contains(reason ?? "")
    }

    /// A download the person stopped. Stop cancels the transfer; Resume starts it again.
    static let stoppedMessage = "You stopped the download. Choose Resume to start it again."

    /// The model's name without its build details: "Gemma 4 E4B", not
    /// "Gemma 4 E4B · 4-bit (oQ4e) + MTP". The detailed setup keeps the full label.
    static func plainLabel(_ label: String) -> String {
        label.components(separatedBy: " · ").first.map { $0.trimmingCharacters(in: .whitespaces) } ?? label
    }

    /// Space a download needs while it runs: the model, plus room for the engine
    /// to unpack it, in whole GB: about 8 GB for Gemma Harbor (5.5 GB), 6 GB for Gemma 4 E2B
    /// (3.9 GB, the 8 GB Macs' model), so a small Mac isn't told to free space it doesn't need.
    static func spaceNeeded(sizeGb: Double?) -> Double { ((sizeGb ?? 5.5) * 1.45).rounded(.up) }

    /// Said before Download when the Mac is short of space, instead of failing
    /// part-way through with a generic message.
    static func diskWarning(freeBytes: Int64?, sizeGb: Double?) -> String? {
        guard let freeBytes else { return nil }
        let free = Double(freeBytes) / 1e9, needed = spaceNeeded(sizeGb: sizeGb)
        guard free < needed else { return nil }
        return String(format: "This Mac has %.1f GB free; the download needs about %.0f GB. Free up some space first.",
                      free, needed)
    }

    /// How long Harbor looks for the person's own oMLX before saying anything is wrong:
    /// a start from cold, or one that lists its models late, can take a while. Past it
    /// the step offers Try again even when Harbor never got to start oMLX by itself, so
    /// the step never spins with no button.
    static let connectGrace: TimeInterval = 30

    /// Whether the search for the person's own oMLX is still inside `connectGrace`.
    /// `waited`: nil before the search has begun, which counts as just started.
    static func stillLooking(waited: TimeInterval?) -> Bool {
        waited.map { $0 < connectGrace } ?? true
    }

    /// `.startingEngine` needs a click. The built-in engine: Harbor's own start finished
    /// without an engine, or a start failed. The person's own oMLX (`ownOmlx`): only
    /// once the search window has passed, so an automatic start that returned early
    /// or failed doesn't show Try again before oMLX has had its time to answer.
    static func startStalled(autoStarted: Bool, failed: Bool, ownOmlx: Bool, waited: TimeInterval) -> Bool {
        ownOmlx ? waited >= connectGrace : (autoStarted || failed)
    }

    /// The step-1 card's title while the engine isn't up. The person's own oMLX is
    /// being looked for, not failing, however far into the search it is.
    static func startingTitle(ownOmlx: Bool) -> String {
        ownOmlx ? "Looking for your oMLX…" : "Getting Harbor ready…"
    }

    /// What step 1 does by itself while it looks for the person's own oMLX (`connecting`:
    /// setup is on their oMLX). The wait is always timed, so Try again appears after `connectGrace` even when
    /// setup was finished and the window opened again (Permissions…). Only an
    /// unfinished first run starts their oMLX by itself (FirstRunSetup.drivesModel);
    /// after that, only a click on Try again starts it.
    static func whileConnecting(setupDone: Bool, connecting: Bool) -> (startsOmlx: Bool, timesGrace: Bool) {
        (connecting && FirstRunSetup.drivesModel(setupDone: setupDone), connecting)
    }

    /// The connecting card's line. Once Try again shows after setup was finished,
    /// nothing is starting their oMLX, so it says plainly that it isn't running.
    static func connectingDetail(setupDone: Bool, stalled: Bool) -> String {
        setupDone && stalled
            ? "Your oMLX isn't running. Choose Try again to start it, or open the oMLX app."
            : "Harbor uses the oMLX app you already have, so there's nothing to download."
    }

    /// How long the window waits for Harbor's service to answer before it says it is
    /// slow and offers Check again: the 3 minutes the notch's own wait allows a cold
    /// first launch (AppDelegate's reachability watch).
    static let serviceStartLimit: TimeInterval = 180

    /// The service has had longer than a slow first launch takes.
    static func serviceSlow(waited: TimeInterval) -> Bool { waited >= serviceStartLimit }

    /// Step 1 needs a click while Harbor hasn't answered yet: its start failed (the
    /// app recorded why, so the card says it at once, with Retry), or it has had
    /// longer than a slow first launch takes. Pure.
    static func startNeedsClick(failure: String?, waited: TimeInterval) -> Bool {
        failure != nil || serviceSlow(waited: waited)
    }

    /// The card's title once Harbor's start has failed. Its detail is the recorded reason.
    static let startFailedTitle = "Harbor couldn't start"

    /// The reason when a failed start came with none.
    static let startFailedFallback = "Harbor stopped while it was starting."

    /// The reason shown for a failed start: the recorded one, or the fallback. Pure.
    static func startFailure(reason: String?) -> String {
        guard let reason, !reason.isEmpty else { return startFailedFallback }
        return reason
    }

    /// The button that starts Harbor again and then asks it once more: Retry after a
    /// failed start, Check again after a slow one. Pure.
    static func startAgainTitle(failed: Bool, checking: Bool) -> String {
        checking ? "Checking…" : (failed ? "Retry" : "Check again")
    }

    /// The last step's footer, beside that button. Pure.
    static func slowStartLine(failed: Bool) -> String {
        failed ? "Harbor couldn't start" : "Harbor is slow to start"
    }

    /// Setup's one test question ran and didn't work (and isn't being asked again
    /// right now). The model is still listed, so step 1 stays on its ready card,
    /// but nothing in the window calls it ready. Pure.
    static func testFailed(result: String?, passed: Bool, testing: Bool) -> Bool {
        result != nil && !passed && !testing
    }

    /// The ready card's title, on step 1 and on How to use. Pure.
    static func readyTitle(label: String, testFailed: Bool) -> String {
        testFailed ? "\(label) is set up, but the test failed" : "\(label) is ready"
    }

    /// Step 1 while the model downloads: it goes on in the corner (item 5A).
    static let downloadingInCorner =
        "Downloading in the corner. Keep going: your Brief works without it, and Harbor says when it's ready."

    /// The ready card's line on How to use (step 6), naming that step's own button,
    /// Continue. Done stays on Finish: the person can still open Harbor and ask again there. Pure.
    static func readyTourDetail(testFailed: Bool) -> String {
        testFailed
            ? "The test question didn't work. You can still open Harbor, or go back to the Welcome step and try again."
            : "Harbor can answer now. Choose Continue to finish setting up."
    }

    /// The same, in two words, for the step bar and the last step's footer. Pure.
    static func readyShort(testFailed: Bool) -> String {
        testFailed ? "Model test failed" : "Model ready"
    }

    /// How long a cold start has taken, once it is long enough to be worth saying.
    static func waited(_ seconds: Int) -> String? {
        guard seconds >= 20 else { return nil }
        return seconds < 120 ? "\(seconds) s so far" : "\(seconds / 60) min so far"
    }

    /// A transfer that hasn't moved in this long gets "No progress".
    static let noProgressAfter: TimeInterval = 30

    /// "2.5 of 5.5 GB · 10 MB/s · about 6 minutes left": what has arrived, how fast,
    /// and how long is left, each only when it is known. Pure.
    static func progressLine(doneGb: Double, totalGb: Double, speed: String?, secondsLeft: Int?) -> String {
        [String(format: "%.1f of %.1f GB", doneGb, totalGb), speed, timeLeft(secondsLeft)]
            .compactMap { $0 }.joined(separator: " · ")
    }

    /// "about 6 minutes left", rounded the way a person would say it.
    static func timeLeft(_ seconds: Int?) -> String? {
        guard let seconds, seconds > 0 else { return nil }
        if seconds < 60 { return "less than a minute left" }
        let minutes = Int((Double(seconds) / 60).rounded())
        if minutes < 60 { return minutes == 1 ? "about a minute left" : "about \(minutes) minutes left" }
        let hours = Double(minutes) / 60
        return String(format: "about %.1f hours left", hours)
    }
}

/// Whether a download's bytes are still moving. Pure, so it can be checked.
struct DownloadProgressWatch: Equatable {
    private(set) var bytes: Double = -1
    private(set) var movedAt: Date?

    mutating func observe(doneGb: Double, at date: Date) {
        if doneGb != bytes { bytes = doneGb; movedAt = date }
    }

    mutating func reset() { self = DownloadProgressWatch() }

    func stalled(at date: Date) -> Bool {
        guard let movedAt else { return false }
        return date.timeIntervalSince(movedAt) >= FirstRunBrain.noProgressAfter
    }
}

// MARK: - Permissions

/// Hands FirstRunPermissions.offMain's continuation the first answer only: the
/// probe's, or the deadline's nil.
private final class ProbeOnce<Value: Sendable>: @unchecked Sendable {
    private let lock = NSLock()
    private var continuation: CheckedContinuation<Value?, Never>?
    init(_ continuation: CheckedContinuation<Value?, Never>) { self.continuation = continuation }
    func resume(_ value: Value?) {
        lock.lock()
        let pending = continuation
        continuation = nil
        lock.unlock()
        pending?.resume(returning: value)
    }
}

/// At most one probe of a kind at a time (Full Disk Access; the Calendar and the
/// Reminders read, one gate each). A probe stalled past its deadline
/// still holds its thread until the disk answers; while it does, the next refresh
/// starts none and keeps the row's last answer, so a stalled disk costs one blocked
/// thread, not one per refresh (Auditor note on #105).
final class FullDiskAccessProbeGate: @unchecked Sendable {
    static let shared = FullDiskAccessProbeGate()
    private let lock = NSLock()
    private var running = false
    private var enteredAt: TimeInterval = 0
    private var holder: UInt64 = 0
    /// Probes given up on that have not returned yet.
    private var abandoned: Set<UInt64> = []
    /// nil: a probe that never returns holds the gate until it does (Full Disk Access,
    /// one blocked thread at most). Set: after this long the probe is given up on and the
    /// next one may start (Calendar and Reminders, so one hung EventKit call can't hold a
    /// permission row until relaunch), at most `maxAbandoned` of them at once.
    let abandonAfter: TimeInterval?
    static let maxAbandoned = 3

    init(abandonAfter: TimeInterval? = nil) { self.abandonAfter = abandonAfter }

    /// Claims the gate; false when a probe is still running.
    func enter() -> Bool { claim(now: Date().timeIntervalSince1970) != nil }

    /// Claims the gate and returns the claim's token; nil while a probe runs that isn't
    /// yet given up on, or when too many given-up probes are still out.
    func claim(now: TimeInterval) -> UInt64? {
        lock.lock(); defer { lock.unlock() }
        if running {
            guard let after = abandonAfter, now - enteredAt >= after,
                  abandoned.count < Self.maxAbandoned else { return nil }
            abandoned.insert(holder)
        }
        holder &+= 1
        running = true
        enteredAt = now
        return holder
    }

    func leave() { lock.lock(); running = false; lock.unlock() }

    /// Ends the claim `token`: a given-up probe that returns late leaves a newer claim alone.
    func leave(_ token: UInt64) {
        lock.lock(); defer { lock.unlock() }
        abandoned.remove(token)
        if token == holder { running = false }
    }

    var inFlight: Bool { lock.lock(); defer { lock.unlock() }; return running }

    /// A probe has hung: one given up on hasn't returned, or the running one is past
    /// `abandonAfter`. Its row must not keep an answer it can no longer check.
    func hung(now: TimeInterval) -> Bool {
        lock.lock(); defer { lock.unlock() }
        if !abandoned.isEmpty { return true }
        guard running, let after = abandonAfter else { return false }
        return now - enteredAt >= after
    }
}

@MainActor
final class FirstRunPermissions: ObservableObject {
    /// `mail` is Automation for Mail and Notes, which only helps while those apps
    /// are open; `messages` is Automation for Messages, which sends the texts the
    /// person approves in Ask (OutboundSender.sendMessage), asked at that first
    /// send (or from its row in Settings › Privacy); `fullDiskAccess` is what reads
    /// Messages, and Mail and Notes when they are closed. `screenRecording` and
    /// `accessibility` are asked through Permissions' own click-time requests, so
    /// only the microphone and per-app Automation wait until first use. Full Disk
    /// Access sits right under Contacts on every list (2026-12-07, the owner's ask).
    enum Item: String, CaseIterable, Identifiable {
        case calendar, reminders, mail, messages, contacts, fullDiskAccess, notifications, screenRecording, accessibility

        /// Under the step's "More access" disclosure: nothing in setup or a first
        /// answer needs them, so they never count toward "still off" or hold the
        /// step open.
        var isExtra: Bool { self == .screenRecording || self == .accessibility }
        static let core = allCases.filter { !$0.isExtra }
        /// The three the setup window asks about: Calendar and Reminders, what Brief and Day
        /// are built on, and Contacts, so names show instead of numbers. Full Disk Access and
        /// the two Automation rows come on the last page, "Get more from Harbor"
        /// (OnboardingAccessPage), all optional. Every other one is asked when a task first
        /// needs it: Messages at the first text you approve (OutboundSender.sendMessage),
        /// Notifications when Harbor first has an alert for you (Notifications.deliver), the
        /// microphone at the first voice ask, Screen Recording and Accessibility at the first
        /// look at your screen, Study read or Smart Search. Settings › Privacy lists them all.
        static let setup: [Item] = [.calendar, .reminders, .contacts]
        var id: String { rawValue }
    }
    enum State: Equatable { case checking, notAsked, allowed, notAllowed, notOnThisMac }

    @Published private(set) var states: [Item: State] = [:]
    /// Rows with a question up right now. Per row, not one lock: the Mail & Notes check
    /// waits until the person answers, and its prompt can sit behind Mail (opened hidden
    /// to ask), so a single lock left every other Allow button, Reminders included,
    /// doing nothing until then.
    @Published private(set) var asking: Set<Item> = []
    /// Mail & Notes or Messages whose question macOS still has up after
    /// `automationPatience`: the row is let go, says where the question is, and can
    /// ask again, while the first ask finishes whenever the person answers.
    @Published private(set) var waiting: Set<Item> = []
    /// Which click owns a row's "Asking…", so an ask that was let go can't clear
    /// the next one's when it finally returns.
    private var askTokens: [Item: UUID] = [:]
    /// Calendar or Reminders asked, and macOS recorded no answer (see eventKitUnanswered).
    @Published private(set) var unanswered: [Item: Bool] = [:]
    /// Calendar or Reminders that macOS said yes to, yet still can't be read (eventKitStaleGrant).
    @Published private(set) var staleGrant: Set<Item> = []
    /// Calendar or Reminders that the proof lets in, but whose reader still came back
    /// with nothing (eventKitNeedsRelaunch): the row says to quit and reopen Harbor.
    @Published private(set) var needsRelaunch: Set<Item> = []
    /// The row whose last Start over macOS refused (Permissions.startOver false).
    @Published private(set) var startOverFailed: Item?
    /// Mail & Notes or Messages whose app could not be asked about on the last
    /// click: it had not finished opening, so macOS had nobody to ask about and
    /// showed nothing (see automationReached).
    @Published private(set) var notReached: Set<Item> = []
    /// Mail & Notes or Messages whose grant macOS has dropped since it was last
    /// Allowed (an update that changed how Harbor is signed does this once), so the
    /// row can say why it asks again instead of looking random.
    @Published private(set) var resetItems: Set<Item> = []
    /// Read with the rest, so the Contacts row and the footer's count agree on it.
    @Published private(set) var messagesReadable = false
    /// Notifications are allowed but quiet (provisional): the page can offer full alerts.
    @Published private(set) var notificationsProvisional = false
    private var activeObserver: NSObjectProtocol?
    private var poll: Task<Void, Never>?

    func state(_ item: Item) -> State { states[item] ?? .checking }
#if HARBOR_NOTCH_QA
    /// The notch's render fixture: fixed states, nothing read from this Mac.
    func qaShow(states: [Item: State], asking: Set<Item> = [], waiting: Set<Item> = [], messagesReadable: Bool = true) {
        self.states = states
        self.asking = asking
        self.waiting = waiting
        self.messagesReadable = messagesReadable
    }
#endif
    /// The step's footer: every row is optional, so no "N of M" score, only how
    /// many of the setup rows (Item.setup) could still be switched on (a Mac
    /// without Messages data is not one). The rest are asked at use, so never counted.
    static func summary(_ states: [Item: State], messagesReadable: Bool = true) -> String {
        let off = Item.setup.filter { states[$0] == .notAsked || states[$0] == .notAllowed }.count
        return off == 0 ? "All optional · nothing left off" : "All optional · \(off) still off"
    }

    /// Every setup row has an answer from macOS, whichever it was.
    static func allAnswered(_ states: [Item: State], messagesReadable: Bool) -> Bool {
        Item.setup.allSatisfy { isDecided(states[$0] ?? .checking) }
    }

    var allAnswered: Bool { Self.allAnswered(states, messagesReadable: messagesReadable) }

    /// An answer the row can't change by asking again.
    static func isDecided(_ state: State) -> Bool {
        state == .allowed || state == .notAllowed || state == .notOnThisMac
    }

    /// What a row says about itself, next to its button. `calendarAddOnly` as in isAddOnly.
    static func label(_ item: Item, _ state: State, calendarAddOnly: Bool? = nil) -> String {
        switch state {
        case .checking: return ""
        case .notAsked: return "Not set"
        case .allowed: return "Allowed"
        case .notAllowed:
            if isAddOnly(item, state, calendarAddOnly: calendarAddOnly) { return "Add only" }
            return settingsThroughRequest(item) ? "Needs System Settings" : "Denied"
        case .notOnThisMac: return "Not needed"
        }
    }

    /// Calendar set to "Add Events Only" for Harbor in System Settings. Reads
    /// macOS's answer; never asks. Reminders has no such setting.
    nonisolated static func calendarAddOnly() -> Bool {
        EKEventStore.authorizationStatus(for: .event) == .writeOnly
    }

    /// The Calendar row, not allowed because Harbor may only add events. It stays
    /// not allowed (Day and Brief can't read events with it) and its button still
    /// opens System Settings, but Harbor is already listed and switched on there,
    /// so "Denied" and "switch Harbor on" would send the person looking for a
    /// switch that isn't off: the row says to choose Full Access instead. The
    /// copy rules take macOS's answer as `calendarAddOnly` so they stay pure;
    /// nil reads it from this Mac, and only for this one row.
    nonisolated static func isAddOnly(_ item: Item, _ state: State, calendarAddOnly: Bool?) -> Bool {
        item == .calendar && state == .notAllowed && (calendarAddOnly ?? Self.calendarAddOnly())
    }

    /// The Full Disk Access row's promise, before System Settings opens.
    /// 2026-12-17, the owner: say plainly that Harbor may have to quit and reopen, and
    /// offer it (the Reopen Harbor prompt, AccessProbeMonitor), so it isn't a surprise.
    static let fullDiskAccessRelaunchNote =
        "If macOS needs Harbor to quit and reopen, a Reopen Harbor button shows here. Setup picks up right here."

    /// Screen Recording only takes effect once Harbor quits and reopens.
    static let screenRecordingRelaunchNote =
        "It starts working once Harbor quits and reopens. That's expected: setup picks up right here."

    /// Rows whose turned-down state is fixed in System Settings, through the row's
    /// own request(): Full Disk Access can't be asked for, and Screen Recording and
    /// Accessibility show macOS's question only once (Permissions.surface).
    static func settingsThroughRequest(_ item: Item) -> Bool {
        item == .fullDiskAccess || item == .screenRecording || item == .accessibility
    }

    /// Screen Recording and Accessibility, from whether macOS trusts Harbor and whether
    /// Harbor already showed its one question (Permissions' prompted keys). macOS can't
    /// tell "not yet switched on" from "turned down", so once asked, a grant that
    /// isn't there needs System Settings. Pure.
    static func promptOnceState(granted: Bool, promptedBefore: Bool) -> State {
        granted ? .allowed : (promptedBefore ? .notAllowed : .notAsked)
    }

    /// The Screen Recording row's sentence: what it is for, and that it needs Harbor
    /// to quit and reopen before it works.
    static func screenRecordingDetail(_ state: State) -> String {
        let base = "So Harbor can look at your screen when you ask about it."
        switch state {
        case .notAsked: return base + " " + screenRecordingRelaunchNote
        case .notAllowed: return base + " In the page that opens, switch on Harbor. " + screenRecordingRelaunchNote
        default: return base
        }
    }

    /// The Accessibility row's sentence.
    static func accessibilityDetail(_ state: State) -> String {
        let base = "So Harbor can read the window you're asking about."
        return state == .notAllowed ? base + " In the page that opens, switch on Harbor." : base
    }

    /// Contacts puts names on Messages, emails and contact lookups, so it is always
    /// useful on its own without waiting for Full Disk Access (which many macOS 27.4+
    /// users replace with per-folder grants).
    static func contactsUseful(messagesReadable: Bool) -> Bool { true }

    /// Contacts is independent of Full Disk Access: users can allow Contacts at any
    /// time, even if they skip Full Disk Access or grant only specific folders.
    static func contactsWaits(_ states: [Item: State], messagesReadable: Bool) -> Bool {
        false
    }

    /// Re-read while the step is visible: grants made in System Settings arrive
    /// when the person comes back to Harbor.
    func start() {
        guard poll == nil else { return }
        // The live Full Disk Access probe runs every 2 s while a permission page is up.
        AccessProbeMonitor.shared.pageOpened()
        activeObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { _ = Task { await self?.refresh() } }
        }
        // Ends with its owner too, not only on stop(): a view torn down without
        // onDisappear must not leave a 1 s loop running for the life of the app.
        poll = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.refresh()
                try? await Task.sleep(nanoseconds: 1_000_000_000)
            }
        }
    }

    func stop() {
        if poll != nil { AccessProbeMonitor.shared.pageClosed() }
        poll?.cancel()
        poll = nil
        if let activeObserver { NotificationCenter.default.removeObserver(activeObserver) }
        activeObserver = nil
    }

    /// Which read started last, and which result is already on screen: reads
    /// overlap (the poll, a return to Harbor, the end of a click), and a slow one
    /// that began before a grant must not land after a newer one and put the old
    /// answer back.
    private var refreshStarted = 0
    private var refreshApplied = 0

    func refresh() async {
        refreshStarted += 1
        let generation = refreshStarted
        // The slow reads first, the instant ones last, so a grant made while this
        // waited is the one it reports.
        let notifications = await Self.notificationsState()
        var provisional = false
        if Bundle.main.bundleURL.pathExtension == "app" { provisional = await Notifications.isProvisional() }
        // Remembered across closes and relaunches (see resolveAutomation): a closed
        // Mail or Notes can't be asked about, and that is not a removed grant.
        // Only the probes here: what they found is weighed and remembered below, once this
        // read is known to be the newest. A stale read that is dropped must not overwrite
        // an answer a newer one (or request()) already stored.
        let mailRead = await Self.automationProbe(ask: false)
        let messagesRead = await Self.messagesAutomationProbe(ask: false)
        // Off the main thread and bounded: a probe that stalls keeps the row's last answer.
        let fullDiskAccess = await Self.fullDiskAccessStateOffMain() ?? states[.fullDiskAccess] ?? .checking
        let readable = await Task.detached { Self.messagesReadable() }.value
        // Calendar and Reminders: macOS's status, and while it says not decided, whether a
        // new store really sees anything (eventKitProof), off the main thread and bounded.
        var proofs: [EKEntityType: EventKitProof] = [:]
        for entity in [EKEntityType.event, .reminder] where Self.eventKitStatus(entity) == .notDetermined {
            if let proof = await Self.eventKitProofOffMain(entity) { proofs[entity] = proof }
        }
        guard generation > refreshApplied else { return }
        refreshApplied = generation
        var next: [Item: State] = [:]
        var stale: Set<Item> = []
        var relaunch: Set<Item> = []
        for (item, entity) in [(Item.calendar, EKEntityType.event), (.reminders, .reminder)] {
            let status = Self.eventKitStatus(entity)
            let hung = Self.eventKitGates[entity]?.hung(now: Date().timeIntervalSince1970) ?? false
            next[item] = Self.eventKitState(status: status, proof: proofs[entity],
                                            previous: Self.eventKitPrevious(states[item], probeHung: hung))
            if Self.eventKitNeedsRelaunch(status: status, state: next[item] ?? .checking,
                                          fetchFailed: RemindersWriter.Access.proofs.fetchFailed(entity)) {
                relaunch.insert(item)
            }
            if Self.eventKitStaleGrant(status: status, proof: proofs[entity],
                                       grantedThisLaunch: Self.isGrantedThisLaunch(entity)) {
                stale.insert(item)
            } else if proofs[entity] == nil && status == .notDetermined && staleGrant.contains(item) {
                stale.insert(item)   // a read that didn't answer keeps the line it had
            }
        }
        staleGrant = stale
        needsRelaunch = relaunch
        next[.contacts] = Self.contactsState()
        next[.fullDiskAccess] = fullDiskAccess
        next[.notifications] = notifications
        // Read only (never a prompt): CGPreflight and AXIsProcessTrusted just report.
        // Screen Recording is read by the process once and can stay "off" until
        // Harbor quits and reopens, whatever System Settings shows.
        let defaults = UserDefaults.standard
        next[.screenRecording] = Self.promptOnceState(
            granted: CGPreflightScreenCaptureAccess(),
            promptedBefore: defaults.bool(forKey: Permissions.screenRecordingPromptedKey))
        next[.accessibility] = Self.promptOnceState(
            granted: AXIsProcessTrusted(),
            promptedBefore: defaults.bool(forKey: Permissions.accessibilityPromptedKey))
        next[.mail] = Self.recordAutomation(mailRead, item: .mail)
        next[.messages] = Self.recordAutomation(messagesRead, item: .messages)
        resetItems = Set([Item.mail, .messages].filter { Self.storedAutomation($0) == .reset })
        messagesReadable = readable
        notificationsProvisional = provisional
        waiting = waiting.filter { !Self.isDecided(next[$0] ?? .checking) }
        notReached = notReached.filter { !Self.isDecided(next[$0] ?? .checking) }
        states = next
    }

    func request(_ item: Item) async {
        guard !asking.contains(item) else { return }
        let token = UUID()
        notReached.remove(item)
        asking.insert(item)
        askTokens[item] = token
        defer { if askTokens[item] == token { asking.remove(item); askTokens[item] = nil } }
        // The notch panel sits above normal windows: it tucks away first, so what
        // macOS shows next can't open under it.
        Permissions.stepAside()
        // A prompt for an app that isn't frontmost can open behind whatever the
        // person clicked into during the download (the RemindersWriter pattern).
        NSApp.activate(ignoringOtherApps: true)
        switch item {
        case .calendar, .reminders:
            // The prompt stays in this method (test_onboarding_window): only a click reaches it.
            let entity: EKEntityType = item == .calendar ? .event : .reminder
            let before = EKEventStore.authorizationStatus(for: entity)
            switch Self.eventKitClick(before) {
            case .alreadyAllowed:
                unanswered[item] = nil
            case .openSettings:
                unanswered[item] = nil
                Permissions.openSettingsPane(FirstRunSetupView.settingsPane(item))
            case .ask:
                // macOS waits on its question with no time limit. One that is behind
                // another window, or held up by another row's unanswered question,
                // left this row on "Asking…" until Harbor was reopened: the row is let
                // go like Mail & Notes.
                let patience = letGoIfUnanswered(item, token: token)
                let started = Date()
                var tries = 0
                var after = before
                repeat {
                    // A request that came back with no answer is not repeated on the
                    // store that produced it: the next goes to a new one, with Harbor
                    // in front again.
                    if tries > 0 {
                        eventStores[entity] = nil
                        try? await Task.sleep(for: Self.eventKitRetryPause)
                        NSApp.activate(ignoringOtherApps: true)
                    }
                    tries += 1
                    let store = eventStore(entity)
                    do {
                        let granted = item == .calendar ? try await store.requestFullAccessToEvents()
                                                        : try await store.requestFullAccessToReminders()
                        if granted { Self.noteGranted(entity) }
                    } catch {
                        NSLog("Harbor: macOS did not answer the \(item.rawValue) request: \(error.localizedDescription)")
                    }
                    // The ask's own bookkeeping counts its yes, so a slow macOS isn't asked
                    // twice or blamed for a question it showed. The row never does (eventKitStatus).
                    after = Self.effectiveStatus(EKEventStore.authorizationStatus(for: entity),
                                                 grantedThisLaunch: Self.isGrantedThisLaunch(entity))
                } while Self.eventKitAsksAgain(before: before, after: after, tries: tries)
                patience.cancel()
                // Whatever macOS answered, the row's next read looks again at once.
                RemindersWriter.Access.proofs.forget(entity)
                // After the let-go a newer click may own the row: this late answer
                // must not overwrite what that one shows.
                let ownsRow = askTokens[item] == token || askTokens[item] == nil
                if ownsRow {
                    waiting.remove(item)
                    unanswered[item] = Self.eventKitUnanswered(before: before, after: after)
                }
                if Self.eventKitUnanswered(before: before, after: after) {
                    // Kept for a debug export: how fast macOS came back says whether
                    // its question was ever on screen.
                    let seconds = String(format: "%.1f", Date().timeIntervalSince(started))
                    OnboardingTimeline.record("\(item.rawValue) ask: no answer from macOS after \(tries) tries, \(seconds) s")
                }
            }
        case .contacts:
            _ = try? await CNContactStore().requestAccess(for: .contacts)
        case .notifications:
            _ = await Notifications.requestFirst()
        case .mail:
            // macOS can't ask about an app that isn't running, so Mail and Notes are
            // started in the background first, and closed again once asked.
            var launched: [NSRunningApplication] = []
            for id in Self.automationTargets { if let app = await Self.launchHidden(id) { launched.append(app) } }
            // Only an app Harbor just started needs time to come up before it can be asked.
            if !launched.isEmpty { await Self.waitUntilReached(Self.automationTargets) }
            NSApp.activate(ignoringOtherApps: true)
            let patience = letGoIfUnanswered(item, token: token)
            let answer = await Self.automationState(ask: true)
            patience.cancel()
            waiting.remove(item)
            await noteReach(item, Self.automationTargets)
            // Without Full Disk Access Harbor reads Mail only while Mail is open, so
            // closing it right after a yes left mail empty until the person opened
            // Mail themselves. Notes still closes.
            launched.removeAll { Self.staysOpenAfterAsking($0.bundleIdentifier, item: item, answer: answer) }
            Self.quitAfterAsking(launched)
        case .messages:
            // The same for Messages, on its own target list: its answer never
            // changes the Mail & Notes row or what Mail's reader reports.
            var launched: [NSRunningApplication] = []
            for id in Self.messagesAutomationTargets { if let app = await Self.launchHidden(id) { launched.append(app) } }
            if !launched.isEmpty { await Self.waitUntilReached(Self.messagesAutomationTargets) }
            NSApp.activate(ignoringOtherApps: true)
            let patience = letGoIfUnanswered(item, token: token)
            _ = await Self.messagesAutomationState(ask: true)
            patience.cancel()
            waiting.remove(item)
            await noteReach(item, Self.messagesAutomationTargets)
            Self.quitAfterAsking(launched)
        case .fullDiskAccess:
            // Full Disk Access can't be asked for: open its page and let the person
            // switch Harbor on. The poll notices when they come back. Switching it on
            // makes macOS offer Quit & Reopen, so setup is marked to come back
            // here first (FirstRunSetup.expectRelaunch).
            let defaults = UserDefaults.standard
            FirstRunSetup.expectRelaunch({ defaults.bool(forKey: $0) }, { defaults.set(true, forKey: $0) })
            Permissions.openFullDiskAccessPane()
        case .screenRecording:
            // macOS's question the first time, its Settings page after that
            // (Permissions.requestScreenRecording). It works only after Harbor quits
            // and reopens, which macOS offers once it's switched on, so setup is
            // marked to come back here first, as for Full Disk Access.
            let defaults = UserDefaults.standard
            FirstRunSetup.expectRelaunch({ defaults.bool(forKey: $0) }, { defaults.set(true, forKey: $0) })
            Permissions.requestScreenRecording()
        case .accessibility:
            // The same once-then-Settings rule (Permissions.requestAccessibility).
            Permissions.requestAccessibility()
        }
        await refresh()
    }

    /// What a click on the Calendar or Reminders button does, from macOS's answer
    /// right now. macOS asks once: after a Don't Allow it never shows the question
    /// again, so a second request would look like a button that does nothing.
    enum EventKitClick: Equatable { case ask, openSettings, alreadyAllowed }

    static func eventKitClick(_ status: EKAuthorizationStatus) -> EventKitClick {
        switch status {
        case .notDetermined: return .ask
        case .fullAccess: return .alreadyAllowed
        default: return .openSettings   // denied, restricted, or write-only (Harbor needs full access)
        }
    }

    /// Calendar and Reminders grants macOS confirmed to this launch. Right after a
    /// yes, EKEventStore.authorizationStatus can still say notDetermined for a
    /// second or more in the same process (seen 2026-11-18: Allow pressed, the
    /// request answered YES, two reads later still notDetermined), which showed
    /// "macOS didn't show its question" under a permission just granted. The
    /// request's own yes counts. Main thread only.
    nonisolated(unsafe) private static var grantedThisLaunch: Set<EKEntityType> = []

    static func noteGranted(_ entity: EKEntityType) { grantedThisLaunch.insert(entity) }

    /// Start over drops macOS's saved answer, so the yes noted for this launch no
    /// longer stands for anything: the row must read what macOS says now.
    static func forgetGranted(_ item: Item) {
        switch item {
        case .calendar: grantedThisLaunch.remove(.event)
        case .reminders: grantedThisLaunch.remove(.reminder)
        default: break
        }
    }

    /// Start over for one row, from setup or the notch's permission page: forget macOS's
    /// saved answer (Permissions.startOver) and this launch's yes, then read again.
    /// True when macOS dropped it.
    @discardableResult
    func startOver(_ item: Item) -> Bool {
        let reset = Permissions.startOver(item)
        if reset {
            Self.forgetGranted(item)
            staleGrant.remove(item)
            unanswered[item] = nil
            if let entity = Self.eventKitEntity(item) { RemindersWriter.Access.proofs.forget(entity) }
        }
        startOverFailed = reset ? nil : item
        Task { await refresh() }
        return reset
    }

    /// Whether a yes was noted for this launch (the checks read it).
    static func isGrantedThisLaunch(_ entity: EKEntityType) -> Bool { grantedThisLaunch.contains(entity) }

    /// macOS's answer for Calendar or Reminders as it stands now: what every row, label
    /// and Allow button reads. 2026-12-07: counting this launch's yes here showed "Allowed"
    /// while macOS still said not decided, and the owner believed Calendar and Reminders
    /// were on. A yes macOS hasn't recorded yet shows as not set, with Allow, until the
    /// row's next read finds it.
    /// `raw` is macOS's own read; a check passes a stand-in to prove a noted yes never
    /// changes what it says.
    nonisolated static func eventKitStatus(
        _ entity: EKEntityType,
        raw: (EKEntityType) -> EKAuthorizationStatus = { EKEventStore.authorizationStatus(for: $0) }
    ) -> EKAuthorizationStatus {
        raw(entity)
    }

    /// Pure: a status still reading notDetermined after a confirmed yes is full access.
    /// For the ask's own retry and "no answer" bookkeeping only, never a row's state.
    nonisolated static func effectiveStatus(_ raw: EKAuthorizationStatus, grantedThisLaunch: Bool) -> EKAuthorizationStatus {
        raw == .notDetermined && grantedThisLaunch ? .fullAccess : raw
    }

    /// An ask that left macOS with no answer recorded: its question never showed
    /// (or was dismissed without a choice), so Harbor is still absent from the list.
    static func eventKitUnanswered(before: EKAuthorizationStatus, after: EKAuthorizationStatus) -> Bool {
        before == .notDetermined && after == .notDetermined
    }

    /// How many times one click asks macOS for Calendar or Reminders.
    static let eventKitTries = 2
    static let eventKitRetryPause: Duration = .milliseconds(400)

    /// Whether the same click asks once more: only after an ask macOS left
    /// unanswered, and only until `eventKitTries` is used up. An answer of any
    /// kind is never asked over.
    static func eventKitAsksAgain(before: EKAuthorizationStatus, after: EKAuthorizationStatus, tries: Int) -> Bool {
        eventKitUnanswered(before: before, after: after) && tries < eventKitTries
    }

    /// The Calendar or Reminders row's sentence: what it is for, or, once macOS
    /// has turned it down or never answered, what to do next. `calendarAddOnly`
    /// as in isAddOnly.
    static func eventKitDetail(_ item: Item, base: String, state: State, unanswered: Bool,
                               calendarAddOnly: Bool? = nil, staleGrant: Bool = false,
                               needsRelaunch: Bool = false) -> String {
        let page = item == .reminders ? "Reminders" : "Calendars"
        switch state {
        case .notAllowed where isAddOnly(item, state, calendarAddOnly: calendarAddOnly):
            return "Harbor can only add events, not read your calendar. Click Open System Settings, then click "
                + "Options next to Harbor under Privacy & Security > Calendars and choose Full Access."
        case .notAllowed:
            return "Harbor is off in System Settings. Click Open System Settings, then switch Harbor on under "
                + "Privacy & Security > \(page)."
        case .allowed where needsRelaunch:
            return eventKitRelaunchNote(item)
        case .notAsked where staleGrant:
            return eventKitStaleGrantNote(item)
        case .notAsked where unanswered:
            return "macOS didn't show its question. Quit and reopen Harbor, then click Allow again."
        default:
            return base
        }
    }

    /// One store per kind, kept for the life of the window: the request is
    /// answered against it, so it is not dropped while macOS is asking.
    private var eventStores: [EKEntityType: EKEventStore] = [:]

    private func eventStore(_ entity: EKEntityType) -> EKEventStore {
        let store = eventStores[entity] ?? EKEventStore()
        eventStores[entity] = store
        return store
    }

    /// Calendar and Reminders are two permissions with two Settings pages, so two
    /// rows: one row for both sent a person who denied only Reminders to Calendars.
    /// `raw` as in eventKitStatus: the checks hand it a stand-in. With no read to go on.
    static func eventKitState(
        _ entity: EKEntityType,
        raw: (EKEntityType) -> EKAuthorizationStatus = { EKEventStore.authorizationStatus(for: $0) }
    ) -> State {
        eventKitState(status: eventKitStatus(entity, raw: raw), proof: nil)
    }

    /// The one rule for a Calendar or Reminders row, in setup, on the notch's permission
    /// page and in Settings › Privacy (all read refresh()). Pure.
    /// - full access: Allowed.
    /// - not decided, but a new store does see calendars or lists (`proof`): Allowed, since
    ///   macOS lets Harbor read and only the cached status lags. A noted yes alone never
    ///   is (2026-12-07): it counts only through this read.
    /// - not decided otherwise: Not set, with Allow. `previous` keeps an Allowed a read
    ///   already proved when this read didn't answer in time (`proof` nil).
    /// - denied, restricted or add only: Not allowed, with Open System Settings.
    nonisolated static func eventKitState(status: EKAuthorizationStatus, proof: EventKitProof?,
                                          previous: State? = nil) -> State {
        // The readers' rule: a row is Allowed exactly when Day and Reminders may read.
        if RemindersWriter.Access.readable(status: status, proof: proof) { return .allowed }
        switch status {
        case .notDetermined: return proof == nil && previous == .allowed ? .allowed : .notAsked
        default: return .notAllowed
        }
    }

    /// macOS said yes to this launch's Allow, yet a new store still sees nothing and the
    /// status says not decided: the permission is saved for an older copy of Harbor (a
    /// re-signed build, #104). The row says so and offers Start over instead of going back
    /// to a "Not set" whose Allow can't change anything. Pure.
    nonisolated static func eventKitStaleGrant(status: EKAuthorizationStatus, proof: EventKitProof?,
                                               grantedThisLaunch: Bool) -> Bool {
        status == .notDetermined && grantedThisLaunch && proof == .readsNothing
    }

    /// The proof let Harbor in but the reader's fetch still found nothing: this launch
    /// can't use the grant. Pure.
    nonisolated static func eventKitNeedsRelaunch(status: EKAuthorizationStatus, state: State, fetchFailed: Bool) -> Bool {
        status == .notDetermined && state == .allowed && fetchFailed
    }

    nonisolated static func eventKitRelaunchNote(_ item: Item) -> String {
        RemindersWriter.Access.relaunchReason(item == .reminders ? .reminders : .calendar)
    }

    nonisolated static func eventKitEntity(_ item: Item) -> EKEntityType? {
        switch item {
        case .calendar: return .event
        case .reminders: return .reminder
        default: return nil
        }
    }

    nonisolated static func eventKitStaleGrantNote(_ item: Item) -> String {
        let what = item == .reminders ? "your reminders" : "your calendar"
        return "macOS said yes, but this copy of Harbor still can't see \(what): the permission was saved "
            + "for an older copy of Harbor. Click Start over, then Allow, and macOS asks again for this copy."
    }

    private static func contactsState() -> State {
        switch CNContactStore.authorizationStatus(for: .contacts) {
        case .authorized: return .allowed
        case .notDetermined: return .notAsked
        default: return .notAllowed
        }
    }

    /// Whether Messages' history really opens (TCC, not file modes: access(2)
    /// says yes either way).
    nonisolated static func messagesReadable(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> Bool {
        let fd = open(home.appendingPathComponent("Library/Messages/chat.db").path, O_RDONLY)
        if fd >= 0 { close(fd); return true }
        return false
    }

    /// Full Disk Access shows only in whether those files really open (AccessProbe,
    /// the one live probe): any that does means it is on, even if only some do (a
    /// grant scoped to chosen folders, macOS 27.3). None of them existing means
    /// nothing here needs it yet.
    nonisolated static func fullDiskAccessState(home: URL = FileManager.default.homeDirectoryForCurrentUser) -> State {
        switch AccessProbe.probe(home: home).state {
        case .on, .partial: return .allowed
        case .off: return .notAllowed
        case .unknown: return .notOnThisMac
        }
    }

    /// The probe on a background queue, waited for at most `seconds`; nil when it
    /// didn't answer in time (a stalled disk or network home), or when an earlier probe
    /// is still stuck (`gate`), so the caller keeps what it had. Never on the main
    /// thread, never at startup on its own.
    nonisolated static func fullDiskAccessStateOffMain(within seconds: Double = 2,
                                                       gate: FullDiskAccessProbeGate = .shared,
                                                       probe: @escaping @Sendable () -> State = { fullDiskAccessState() })
        async -> State? {
        await offMain(within: seconds, gate: gate, probe)
    }

    /// `probe` on a background queue, waited for at most `seconds`; nil when it didn't
    /// answer in time or an earlier one under `gate` is still running.
    nonisolated static func offMain<Value: Sendable>(within seconds: Double, gate: FullDiskAccessProbeGate,
                                                     _ probe: @escaping @Sendable () -> Value) async -> Value? {
        guard let token = gate.claim(now: Date().timeIntervalSince1970) else { return nil }
        return await withCheckedContinuation { (continuation: CheckedContinuation<Value?, Never>) in
            let once = ProbeOnce(continuation)
            DispatchQueue.global(qos: .userInitiated).async {
                let value = probe()
                gate.leave(token)
                once.resume(value)
            }
            DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + seconds) { once.resume(nil) }
        }
    }

    /// Whether a new EKEventStore can see any calendar (`.event`) or reminders list
    /// (`.reminder`). Only the list of calendars: no event or reminder is fetched. It is
    /// what macOS really lets this copy of Harbor read, where the class's cached
    /// authorizationStatus can still say notDetermined after a grant (2026-11-18, and
    /// the owner on build 179: Allow did nothing while the row stayed "Not set").
    /// The readers' own proof (RemindersWriter.Access): one rule, one cache.
    typealias EventKitProof = RemindersWriter.Access.Proof

    nonisolated static let eventKitGates: [EKEntityType: FullDiskAccessProbeGate] =
        [.event: FullDiskAccessProbeGate(abandonAfter: RemindersWriter.Access.readAbandonAfter),
         .reminder: FullDiskAccessProbeGate(abandonAfter: RemindersWriter.Access.readAbandonAfter)]

    /// Pure: what a Calendar or Reminders row may keep from its last answer. While the
    /// proof read has hung (the gate gave up on one, or one runs past readAbandonAfter),
    /// nothing: the row falls back to macOS's own status, so a "not decided" shows Allow
    /// again instead of an answer nothing can check until Harbor is relaunched.
    nonisolated static func eventKitPrevious(_ previous: State?, probeHung: Bool) -> State? {
        probeHung ? nil : previous
    }

    /// The proof off the main thread, bounded like the Full Disk Access probe: nil
    /// when it didn't answer within `seconds` or the last one is still running. A proof
    /// read in the last few seconds (Access.proofStandsFor, longer after a read that
    /// found nothing) is used as it is, so the 1 s poll doesn't make a store each time.
    nonisolated static func eventKitProofOffMain(_ entity: EKEntityType, within seconds: Double = 2,
                                                 gate: FullDiskAccessProbeGate? = nil,
                                                 probe: (@Sendable () -> EventKitProof)? = nil) async -> EventKitProof? {
        if probe == nil,
           let standing = RemindersWriter.Access.proofs.fresh(entity, now: Date().timeIntervalSince1970) {
            return standing
        }
        let read: @Sendable () -> EventKitProof = probe ?? { RemindersWriter.Access.proveNow(entity) }
        return await offMain(within: seconds, gate: gate ?? eventKitGates[entity] ?? FullDiskAccessProbeGate(), read)
    }

    private static func notificationsState() async -> State {
        // UNUserNotificationCenter throws outside an app bundle (NotchQA's renders).
        guard Bundle.main.bundleURL.pathExtension == "app" else { return .notAsked }
        switch await UNUserNotificationCenter.current().notificationSettings().authorizationStatus {
        case .authorized, .provisional: return .allowed
        case .notDetermined: return .notAsked
        default: return .notAllowed
        }
    }

    nonisolated static let automationTargets = ["com.apple.mail", "com.apple.Notes"]

    /// Allowed only when both Mail and Notes are. A target that isn't running can't
    /// be asked about (procNotFound), which keeps the last answer macOS gave.
    private static func automationState(ask: Bool) async -> State {
        await Task.detached { automationStateNow(ask: ask) }.value
    }

    /// What one probe of Mail and Notes found. Nothing is remembered.
    private static func automationProbe(ask: Bool) async -> AutomationRead {
        await Task.detached { automationRead(automationStatuses(of: automationTargets, ask: ask)) }.value
    }

    /// What one probe of Messages found. Nothing is remembered.
    private static func messagesAutomationProbe(ask: Bool) async -> AutomationRead {
        await Task.detached { automationRead(automationStatuses(of: messagesAutomationTargets, ask: ask)) }.value
    }

    /// The same answer, on the calling thread (quick unless `ask` shows a prompt).
    nonisolated static func automationStateNow(ask: Bool) -> State {
        automationStateNow(of: automationTargets, item: .mail, ask: ask)
    }

    /// Messages, which OutboundSender scripts to send a text. Kept apart from
    /// `automationTargets` so the Mail & Notes row and its reader checks never
    /// depend on it. System Events (typing a draft) stays asked at use.
    nonisolated static let messagesAutomationTargets = ["com.apple.MobileSMS"]

    private static func messagesAutomationState(ask: Bool) async -> State {
        await Task.detached {
            automationStateNow(of: messagesAutomationTargets, item: .messages, ask: ask)
        }.value
    }

    /// What one probe of the targets found, before the last answer is weighed in.
    enum AutomationRead: Equatable {
        /// Every target answered "allowed".
        case granted
        /// A target running and refused (errAEEventNotPermitted, -1743).
        case denied
        /// A target running and macOS holds no answer (errAEEventWouldRequireUserConsent,
        /// -1744): never asked, or the grant was reset.
        case notAsked
        /// macOS can't say: a target isn't running (procNotFound, -600), or anything else.
        case unknown
    }

    /// What the last definite probe found, kept in UserDefaults so a closed app, a
    /// closed window or a relaunch can't turn it into "Not set". `reset` is a grant
    /// macOS has since dropped (only a real -1744 from a running app says so).
    enum AutomationAnswer: String, Equatable { case allowed, denied, reset }

    nonisolated static func automationKey(_ item: Item) -> String { "harbor.automation.answer.\(item.rawValue)" }

    nonisolated static func storedAutomation(_ item: Item, defaults: AutomationAnswerStore = UserDefaults.standard) -> AutomationAnswer? {
        defaults.string(forKey: automationKey(item)).flatMap(AutomationAnswer.init(rawValue:))
    }

    /// Pure: the OSStatus of each target's probe, as one read. A refusal or a missing
    /// answer from any running target outranks one that can't be reached.
    nonisolated static func automationRead(_ statuses: [OSStatus]) -> AutomationRead {
        if statuses.contains(OSStatus(errAEEventNotPermitted)) { return .denied }
        if statuses.contains(OSStatus(errAEEventWouldRequireUserConsent)) { return .notAsked }
        if !statuses.isEmpty && statuses.allSatisfy({ $0 == noErr }) { return .granted }
        return .unknown
    }

    /// Pure: what the row shows and what is remembered. Only a probe that got a
    /// definite answer from a running app changes the remembered one; "can't say"
    /// (an app that is closed) never reads as a removed permission.
    nonisolated static func resolveAutomation(_ read: AutomationRead, stored: AutomationAnswer?)
        -> (state: State, stored: AutomationAnswer?) {
        switch read {
        case .granted: return (.allowed, .allowed)
        case .denied: return (.notAllowed, .denied)
        case .notAsked: return (.notAsked, stored == .allowed || stored == .reset ? .reset : nil)
        case .unknown:
            switch stored {
            case .allowed: return (.allowed, stored)
            case .denied: return (.notAllowed, stored)
            case .reset, nil: return (.notAsked, stored)
            }
        }
    }

    /// Allowed only when every target is. A target that isn't running can't be
    /// asked about, so it keeps the answer remembered from the last time one could.
    nonisolated static func automationStateNow(of targets: [String], item: Item, ask: Bool,
                                               defaults: AutomationAnswerStore = UserDefaults.standard) -> State {
        recordAutomation(automationRead(automationStatuses(of: targets, ask: ask)), item: item, defaults: defaults)
    }

    /// macOS's answer for each target, in order. Shows its question only with `ask`.
    nonisolated static func automationStatuses(of targets: [String], ask: Bool) -> [OSStatus] {
        var statuses: [OSStatus] = []
        for id in targets {
            var target = AEAddressDesc()
            let created = id.withCString { pointer in
                AECreateDesc(DescType(typeApplicationBundleID), pointer, strlen(pointer), &target)
            }
            guard created == noErr else { statuses.append(OSStatus(procNotFound)); continue }
            statuses.append(AEDeterminePermissionToAutomateTarget(&target, AEEventClass(typeWildCard),
                                                                  AEEventID(typeWildCard), ask))
            AEDisposeDesc(&target)
        }
        return statuses
    }

    /// Pure: every target gave macOS something to answer about (allowed, refused or
    /// not asked yet). An app that is closed or still starting gives procNotFound,
    /// and macOS then shows no question at all, however the request is made.
    nonisolated static func automationReached(_ statuses: [OSStatus]) -> Bool {
        let definite = [noErr, OSStatus(errAEEventNotPermitted), OSStatus(errAEEventWouldRequireUserConsent)]
        return !statuses.isEmpty && statuses.allSatisfy(definite.contains)
    }

    /// How long an app Harbor opened to ask may take to come up. A fixed 1.5 s was not
    /// enough for a first launch (Mail after a macOS update): the ask went out before
    /// the app could be asked about, showed nothing, and left the row as it was.
    nonisolated static let automationStartPatience: Duration = .seconds(20)

    /// Waits, without asking, until every target can be asked about or the patience
    /// runs out.
    private static func waitUntilReached(_ targets: [String]) async {
        let deadline = ContinuousClock.now + automationStartPatience
        while ContinuousClock.now < deadline {
            if await Task.detached(operation: { automationReached(automationStatuses(of: targets, ask: false)) }).value { return }
            try? await Task.sleep(for: .milliseconds(400))
        }
    }

    /// After an ask: whether macOS could be asked at all. Read before Harbor closes
    /// what it opened, and never a prompt.
    private func noteReach(_ item: Item, _ targets: [String]) async {
        let statuses = await Task.detached { Self.automationStatuses(of: targets, ask: false) }.value
        if Self.automationReached(statuses) { notReached.remove(item); return }
        notReached.insert(item)
        OnboardingTimeline.record("\(item.rawValue) ask: app not reached \(statuses)")
    }

    /// The row's words when the app could not be asked about. Opening it by hand
    /// always works: Harbor never closes an app the person opened.
    nonisolated static func automationNotReachedNote(_ item: Item) -> String {
        item == .messages
            ? "macOS couldn't ask, because Messages didn't finish opening. Open Messages yourself, then click Allow again."
            : "macOS couldn't ask, because Mail or Notes didn't finish opening. Open both yourself, then click Allow again."
    }

    /// Pure: the note a row adds to its sentence, if any. A question still up
    /// comes first; "couldn't ask" only matters while the row can still ask.
    static func rowNote(_ item: Item, _ state: State, waiting: Bool, notReached: Bool, reset: Bool) -> String? {
        if waiting { return automationWaitingNote }
        if notReached && state == .notAsked { return automationNotReachedNote(item) }
        return reset ? automationResetNote : nil
    }

    /// Weighs a probe against the remembered answer, remembers the result, and
    /// returns what the row shows.
    nonisolated static func recordAutomation(_ read: AutomationRead, item: Item,
                                             defaults: AutomationAnswerStore = UserDefaults.standard) -> State {
        let stored = storedAutomation(item, defaults: defaults)
        let resolved = resolveAutomation(read, stored: stored)
        // Write only a change, and never on a read that can't say: the 1 s poll's
        // stale read must not overwrite an answer request() just recorded.
        if read != .unknown, resolved.stored != stored {
            if let answer = resolved.stored { defaults.set(answer.rawValue, forKey: automationKey(item)) }
            else { defaults.removeObject(forKey: automationKey(item)) }
        }
        return resolved.state
    }

    /// How long an Automation question may stay up before its row is let go.
    /// macOS waits for the answer with no time limit, and its dialog can end up
    /// behind other windows, which left the row on "Asking…" with no way out.
    nonisolated static let automationPatience: Duration = .seconds(15)

    /// After `automationPatience`, the row that `token`'s click still holds moves
    /// from "Asking…" to waiting. The ask itself carries on.
    private func letGoIfUnanswered(_ item: Item, token: UUID) -> Task<Void, Never> {
        Task { [weak self] in
            try? await Task.sleep(for: Self.automationPatience)
            guard !Task.isCancelled, let self, self.askTokens[item] == token else { return }
            self.asking.remove(item)
            self.askTokens[item] = nil
            self.waiting.insert(item)
        }
    }

    /// The row's button while macOS has no answer: Allow, Asking… while the
    /// question is new, Ask again once it has been up a while.
    static func allowTitle(_ item: Item, asking: Bool, waiting: Bool) -> String {
        if asking { return "Asking…" }
        if item == .fullDiskAccess { return "Open System Settings" }
        return waiting ? "Ask again" : "Allow"
    }

    /// The row's words while its question is still waiting for an answer.
    static let automationWaitingNote =
        "macOS is still waiting for your answer, and its question may be behind another window. "
            + "Answer it there, or click Ask again."

    /// The row's words when macOS has dropped a grant it once gave.
    static let automationResetNote =
        "macOS forgot this answer, which can happen after Harbor updates. Allow it once more."

    /// Starts the app in the background, unseen, and returns it, so Harbor can close
    /// it again. nil when it was already running (the person's own, never closed
    /// here) or could not be started.
    private static func launchHidden(_ bundleID: String) async -> NSRunningApplication? {
        guard !NSWorkspace.shared.runningApplications.contains(where: { $0.bundleIdentifier == bundleID }),
              let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID) else { return nil }
        let config = NSWorkspace.OpenConfiguration()
        config.activates = false
        config.hides = true
        config.addsToRecentItems = false
        return try? await NSWorkspace.shared.openApplication(at: url, configuration: config)
    }

    /// Whether to close an app Harbor opened just to ask: only one Harbor started itself,
    /// that is still out of sight, and that the person didn't bring forward while the
    /// prompt was up. Anything they opened or began using stays open.
    nonisolated static func quitsAfterAsking(launchedByHarbor: Bool, isHidden: Bool, isActive: Bool) -> Bool {
        launchedByHarbor && isHidden && !isActive
    }

    /// Pure: an app Harbor opened to ask that it then leaves running. Only Mail, and
    /// only after a yes: the grant's first read (AppDelegate.resyncReaders) and
    /// every later one script Mail, which needs it open.
    nonisolated static func staysOpenAfterAsking(_ bundleID: String?, item: Item, answer: State) -> Bool {
        item == .mail && bundleID == "com.apple.mail" && answer == .allowed
    }

    /// Closes what Harbor opened to ask, politely: the app saves and quits like any
    /// other, and is never forced.
    private static func quitAfterAsking(_ launched: [NSRunningApplication]) {
        for app in launched where !app.isTerminated
            && quitsAfterAsking(launchedByHarbor: true, isHidden: app.isHidden, isActive: app.isActive) {
            app.terminate()
        }
    }
}

// MARK: - Open at login

/// "Open Harbor when you log in", on the last step: opt-in, off until the person
/// switches it on. Harbor never adds itself to Login Items: only the toggle calls set(_:).
@MainActor
final class LaunchAtLogin: ObservableObject {
    @Published private(set) var status: SMAppService.Status
    @Published private(set) var problem: String?

    /// `readNow` reads macOS as the object is made, so a row's first frame is
    /// already right (Settings › General): read later, a pending approval swapped
    /// the one-line subtitle for the longer note and flipped the switch a frame
    /// after the page laid out. Without it the status waits for read(), as the
    /// first-run window's fixtures need.
    init(readNow: Bool = false) {
        status = readNow ? SMAppService.mainApp.status : .notRegistered
    }

    func read() { status = SMAppService.mainApp.status }

    func set(_ on: Bool) {
        problem = nil
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            OnboardingTimeline.record(on ? "open at login on" : "open at login off")
        } catch {
            NSLog("Harbor: login item \(on ? "register" : "unregister") failed: \(error.localizedDescription)")
            problem = Self.problem(turningOn: on)
        }
        read()
    }

    /// The switch reads on while macOS holds the request, approved or not, so
    /// switching it off takes it back.
    static func isOn(_ status: SMAppService.Status) -> Bool { status == .enabled || status == .requiresApproval }

    /// Said under the switch when macOS wants the person's own yes first.
    static func note(_ status: SMAppService.Status) -> String? {
        status == .requiresApproval
            ? "macOS needs your OK: switch Harbor on in System Settings › General › Login Items."
            : nil
    }

    static func problem(turningOn: Bool) -> String {
        turningOn
            ? "Harbor couldn't add itself just now. You can add it in System Settings › General › Login Items."
            : "Harbor couldn't take itself off just now. You can remove it in System Settings › General › Login Items."
    }
}

// MARK: - View

struct FirstRunSetupView: View {
    typealias Step = OnboardingStep

    @ObservedObject var setup: SetupGuideModel
    @ObservedObject var knowYou: KnowYouModel
    @ObservedObject var google: GoogleAccountModel
    @StateObject private var permissions = FirstRunPermissions()
    @StateObject private var launchAtLogin = LaunchAtLogin()
    /// Today's Brief on Your apps, read without the model (OnboardingBrief.swift).
    @StateObject private var brief = OnboardingBriefLoader()
    /// Step 1's Skip local download sheet, and the page it opens on.
    @State private var skipChoice: OnboardingSkipDownload.Choice?
    @ObservedObject private var notices = NotchSetupNotices.shared
    @ObservedObject private var askSuggestions = AskSuggestions.shared
    @ObservedObject private var display = DisplayGeometry.shared
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var step: Step
    @State private var appliedModel: String?
    @State private var openedAt = Date()
    @State private var progressWatch = DownloadProgressWatch()
    /// A finished download the engine still hadn't listed after 30 s.
    @State private var stuckDownload: String?
    /// When the current wait for the engine to list a finished download began.
    @State private var waitingSince: Date?
    /// When step 1 began looking for the person's own oMLX (FirstRunBrain.connectGrace).
    @State private var connectingSince: Date?
    @State private var connectGraceTick = 0
    /// Redraws once FirstRunBrain.serviceStartLimit has passed, so the last step's
    /// footer offers Check again on time too.
    @State private var serviceSlowTick = 0
    /// ⌥Space opened Ask while this window was up (Notification.Name.harborAskHotkeyPressed).
    @State private var askKeyPressed = false
    /// The one automatic test once Harbor is ready (it also loads the model).
    @State private var testedOnce = false
    @State private var showAdvanced = false
    /// The last step's other ways in (Messages, Mail and Notes Automation), folded away.
    @State private var showOtherWays = false
    /// How to use's sample tour, in a popover.
    @State private var showExample = false
    /// Full Disk Access's live probe: its Reopen Harbor prompt shows on the last step too.
    @ObservedObject private var probe = AccessProbeMonitor.shared
    /// The calendar card (OnboardingCalendarSyncCard): the choice, the calendars and the last refusal.
    @State private var calendarSyncOn = DayCalendarSyncSettings.isEnabled()
    @State private var calendarSyncDeclined = false
    @State private var calendarSyncChoices: [DayCalendarChoice] = []
    @State private var calendarSyncSelection = ""
    @State private var calendarSyncMessage: String?
    var openDetailedSetup: () -> Void
    /// Closes the window and opens the notch on Ask; with a prompt, Ask's box
    /// holds it, unsent.
    var finish: (_ prompt: String?) -> Void
    /// Every permission read, so a new grant is read at once.
    var permissionsChanged: ([FirstRunPermissions.Item: FirstRunPermissions.State]) -> Void
    /// Where the person is, saved so setup picks up there after a quit.
    var stepChanged: (Step) -> Void
    /// Whether ⌥Space and ⌥⇧Space really belong to Harbor on this Mac.
    var askKeyRegistered: Bool
    var voiceKeyRegistered: Bool
    /// First-run setup already finished: the window was opened again (Permissions…,
    /// a Brief link), so it leaves the model alone (FirstRunSetup.drivesModel).
    var setupDone: Bool
    /// About you was finished or explicitly skipped here.
    var aboutYouDecided: () -> Void
    /// NotchQA's renders: the Google step shows its fixture and never asks the service.
    var qaFixture = false
#if HARBOR_NOTCH_QA
    /// NotchQA's renders: fixed permission states, so rows show their buttons instead of waiting on this binary.
    var qaPermissionStates: [FirstRunPermissions.Item: FirstRunPermissions.State]?
    /// NotchQA's renders: a fixed Brief for the preview, so it shows without the service.
    var qaBrief: OnboardingBriefDigest?
    /// NotchQA's renders: open the You step's Change list and optionally trigger a cap warning.
    var qaCustomizeChanging = false
    var qaCustomizeBlockedTab: NotchTab?
    /// NotchQA's renders: override external-oMLX search grace so .unavailable renders cleanly.
    var qaStillLookingOverride: Bool?
#endif
    /// Closes the window without finishing setup: the model is still on its way,
    /// and Harbor opens once it can answer (FirstRunSetup.gatesUse).
    var closeForNow: () -> Void
    /// Why Harbor's own start last failed, if it did and nothing has answered since
    /// (the app's record of it), read when the window opens.
    var recordedStartFailure: () -> String?
    /// Starts Harbor again after a failed or slow start.
    var restartHarbor: () -> Void
    /// When a click on the notch, the menu bar icon or a shortcut was held back
    /// while the model downloads, so the window says why it came forward.
    @State private var heldBackAt: Date?
    /// Harbor's start failed while nothing had answered yet: step 1 says why, with Retry.
    @State private var startFailure: String?
    /// Bumped when `.harborWildcardTabsChanged` fires so Your tabs' footer switches
    /// reactively from Skip for now to Continue as soon as a persona is picked.
    @State private var tabsChoiceVersion = 0
    /// True once the person has viewed How to use and moved on, so How to use ticks cleanly.
    @State private var visitedTour = false

    init(setup: SetupGuideModel, knowYou: KnowYouModel, google: GoogleAccountModel,
         initialStep: Step = .brain,
         openDetailedSetup: @escaping () -> Void,
         finish: @escaping (_ prompt: String?) -> Void,
         permissionsChanged: @escaping ([FirstRunPermissions.Item: FirstRunPermissions.State]) -> Void = { _ in },
         stepChanged: @escaping (Step) -> Void = { _ in },
         askKeyRegistered: Bool = true, searchKeyRegistered: Bool = true, voiceKeyRegistered: Bool = true,
         setupDone: Bool = false, aboutYouDecided: @escaping () -> Void = {}, qaFixture: Bool = false,
         recordedStartFailure: @escaping () -> String? = { nil }, restartHarbor: @escaping () -> Void = {},
         closeForNow: @escaping () -> Void = {}) {
        self.setup = setup
        self.closeForNow = closeForNow
        self.recordedStartFailure = recordedStartFailure
        self.restartHarbor = restartHarbor
        self.setupDone = setupDone
        self.aboutYouDecided = aboutYouDecided
        self.qaFixture = qaFixture
        self.knowYou = knowYou
        self.google = google
        _step = State(initialValue: initialStep)
        self.openDetailedSetup = openDetailedSetup
        self.finish = finish
        self.permissionsChanged = permissionsChanged
        self.stepChanged = stepChanged
        self.askKeyRegistered = askKeyRegistered
        // Smart Search is retired, so ⌘⇧F is no longer taught: `searchKeyRegistered`
        // is accepted only until AppDelegate stops passing it.
        self.voiceKeyRegistered = voiceKeyRegistered
    }

    private var brain: FirstRunBrain {
        FirstRunBrain.from(status: setup.status, downloads: setup.downloads, stillLooking: stillLooking)
    }

    /// The search for the person's own oMLX is inside its window (connectGraceTick
    /// redraws at the end, so the failure copy appears on time).
    private var stillLooking: Bool {
#if HARBOR_NOTCH_QA
        if let override = qaStillLookingOverride { return override }
#endif
        _ = connectGraceTick
        return FirstRunBrain.stillLooking(waited: connectingSince.map { Date().timeIntervalSince($0) })
    }

    private var windowChrome: some View {
        VStack(spacing: 0) {
            stepBar
            Divider().overlay(Theme.hairline)
            ScrollView {
                heldBackLine
                Group {
                    switch step {
                    case .brain: brainStep
                    case .permissions: permissionsStep
                    case .google: OnboardingGoogleStep(model: google, refreshes: !qaFixture)
                    case .knowYou: knowYouStep
                    case .customize:
#if HARBOR_NOTCH_QA
                        OnboardingCustomizeStep(qaInitiallyChanging: qaCustomizeChanging,
                                                qaTriggerBlockedTab: qaCustomizeBlockedTab)
#else
                        OnboardingCustomizeStep()
#endif
                    case .tour: tourStep
                    case .access: accessStep
                    }
                }
                .padding(.horizontal, 40).padding(.top, 18).padding(.bottom, 16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .scrollIndicators(.visible)
            Divider().overlay(Theme.hairline)
            footer
        }
        .frame(width: FirstRunSetup.width)
        .frame(minHeight: FirstRunSetup.floorHeight, maxHeight: .infinity)
        .background(OnboardingBackdrop())
        .foregroundStyle(Theme.textPrimary)
        .preferredColorScheme(.dark)
    }

    private var observedWindow: some View {
        windowChrome
            .onChange(of: brain) { _, next in
                drive(next)
                watchProgress(next)
            }
            // An error belongs to the stage it happened in: a red line from a failed
            // start or download must not sit under the next one.
            .onChange(of: brain.stage) { _, _ in
                announce(brain)
                record(brain)
                // The search window belongs to the whole look for their oMLX, not to one
                // stage of it: ending it when the card changes would restart it forever.
                if setup.status?.usesOwnOmlx != true { connectingSince = nil }
                // Harbor answered, so an earlier failed start is behind it.
                if brain != .checking { startFailure = nil }
                if setup.busy == nil, setup.messageIsError {
                    setup.message = nil
                    setup.messageIsError = false
                }
            }
            .onAppear {
                drive(brain)
                // A download that was already frozen when the window opened never changes
                // `brain`, so the No progress clock starts here, as the notch's row does.
                watchProgress(brain)
                // A start that failed before this window opened (or reopened) is said here too.
                if brain == .checking { startFailure = recordedStartFailure() }
                OnboardingTimeline.record("window opened at \(step)")
                // A window that opens on a model already ready (or stuck) never sees the
                // stage change that records it.
                record(brain)
                DispatchQueue.main.asyncAfter(deadline: .now() + FirstRunBrain.serviceStartLimit + 0.1) {
                    serviceSlowTick += 1    // redraw, so `stalled` sees the service's time pass
                }
                if !qaFixture { launchAtLogin.read() }
#if HARBOR_NOTCH_QA
                // A render with fixed states never reads this Mac: a live read landing after
                // qaShow would put the real grants in the picture.
                let liveReads = qaPermissionStates == nil
                if let states = qaPermissionStates { permissions.qaShow(states: states) }
#else
                let liveReads = true
#endif
                // One read up front: the last step's prompts follow what is allowed.
                if liveReads { Task { await permissions.refresh() } }
                if liveReads && (step == .permissions || step == .access) { permissions.start() }
#if HARBOR_NOTCH_QA
                if let fixture = qaBrief { brief.qaShow(fixture) }
#endif
                // A Mac that already allowed a source (a reopened window) reads its Brief once
                // that is known (briefStates' first read), without counting it as a grant.
                syncBriefLoader()
                if step == .tour || step == .access { visitedTour = true }
                // The model outlives the window: each opening reads the profile afresh.
                if !qaFixture { Task { await knowYou.reload() } }
                knowYou.onClose = { _ in
                    aboutYouDecided()
                    step = .customize
                }
            }
    }

    var body: some View {
        observedWindow
        .onReceive(permissions.$states) { states in if !states.isEmpty { permissionsChanged(states) } }
        .onReceive(NotificationCenter.default.publisher(for: .harborWildcardTabsChanged)) { _ in
            tabsChoiceVersion += 1
        }
        .onChange(of: step) { _, next in
            syncBriefLoader()
            if next == .tour || next == .access { visitedTour = true }
            if next == .permissions || next == .access { permissions.start() } else { permissions.stop() }
            if next == .permissions, !qaFixture { launchAtLogin.read() }
            if next == .tour { Task { await permissions.refresh() } }
            OnboardingTimeline.record("step \(next)")
            stepChanged(next)
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborHeldUntilModelReady)) { _ in
            heldBackAt = Date()
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborAskHotkeyPressed)) { _ in
            if !askKeyPressed { OnboardingTimeline.record("ask shortcut worked") }
            askKeyPressed = true
        }
        // Harbor's own start stopped before it ever answered: say why at once, with
        // Retry, instead of minutes of Starting Harbor.
        .onReceive(NotificationCenter.default.publisher(for: .harborBackendStartFailed)) { note in
            guard brain == .checking else { return }
            startFailure = FirstRunBrain.startFailure(reason: note.userInfo?["reason"] as? String)
            OnboardingTimeline.record("start failed")
        }
        .onDisappear {
            permissions.stop()
            brief.stop()
        }
        // The first minute: a new grant of a source the Brief reads asks for today at
        // once, then every 1.5 s for a while, so the Brief is up within seconds.
        .onChange(of: briefStates) { before, now in
            let granted = now.contains { item, state in
                OnboardingBriefPace.isNewGrant(before: before[item].map { "\($0)" }, after: "\(state)")
            }
            if granted && briefPolls {
                OnboardingTimeline.record("brief source allowed")
                brief.noteGrant()
            } else {
                syncBriefLoader()
            }
        }

        .sheet(item: $skipChoice) { choice in
            OnboardingSkipDownloadSheet(choice: choice, refreshes: !qaFixture,
                                        detectedEngines: setup.status?.engines ?? [],
                                        openDetailedSetup: {
                skipChoice = nil
                openDetailedSetup()
            }, done: {
                skipChoice = nil
                // A connected app or cloud key changes what Harbor needs: read setup again.
                if !qaFixture { Task { await setup.refresh() } }
            })
        }
        // The automatic start of the person's oMLX may have been skipped (a request in
        // flight, a stale status) while the brain stayed the same: try again as either clears.
        .onChange(of: setup.statusIsCurrent) { _, _ in retryStart() }
        .onChange(of: setup.busy) { _, _ in retryStart() }
    }

    /// The sources the Brief preview reads that are allowed now: Calendar, Reminders,
    /// and Mail (by Automation, or Full Disk Access for the on-disk read).
    private var briefSources: Set<FirstRunPermissions.Item> {
        Set([FirstRunPermissions.Item.calendar, .reminders, .mail, .fullDiskAccess]
            .filter { permissions.state($0) == .allowed })
    }

    /// What macOS says about each source the Brief reads (not yet read: absent).
    private var briefStates: [FirstRunPermissions.Item: FirstRunPermissions.State] {
        permissions.states.filter { [.calendar, .reminders, .mail, .fullDiskAccess].contains($0.key) }
    }

    /// The loader reads only on Your apps, once a source is allowed, and never in a
    /// render fixture (which must not reach the service on this Mac).
    private var briefPolls: Bool {
        OnboardingBriefPace.polls(onYourApps: step == .permissions, anySourceAllowed: !briefSources.isEmpty,
                                  qaFixture: qaFixture)
    }

    private func syncBriefLoader() {
        if briefPolls { brief.start() } else { brief.stop() }
    }

    /// The bytes are still coming (not finishing or set up): the Brief's lede says so.
    private var brainDownloading: Bool {
        if case .downloading = brain { return true }
        return false
    }

    /// The preview shows a QA fixture and never reads.
    private var briefFixed: Bool {
#if HARBOR_NOTCH_QA
        return qaBrief != nil
#else
        return false
#endif
    }

    private var showsBrief: Bool {
        briefFixed || !qaFixture && OnboardingBriefPace.shows(calendar: briefSources.contains(.calendar),
                                                reminders: briefSources.contains(.reminders),
                                                mail: briefSources.contains(.mail),
                                                fullDiskAccess: briefSources.contains(.fullDiskAccess))
    }

    private func retryStart() {
        if case .startingEngine = brain { drive(brain) }
    }

    /// Times the download's bytes (DownloadProgressWatch): on every change of the
    /// state, and once when the window opens. The clock only restarts when the
    /// byte count moves, and is cleared outside a download.
    private func watchProgress(_ state: FirstRunBrain) {
        if case .downloading(_, _, _, let done, _, _) = state {
            progressWatch.observe(doneGb: done, at: Date())
        } else {
            progressWatch.reset()
        }
    }

    /// The one test question failed: the model is listed, but the window no longer
    /// says it is ready (FirstRunBrain.testFailed).
    private var setupTestFailed: Bool {
        FirstRunBrain.testFailed(result: setup.testResult, passed: setup.testPassed, testing: setup.testing)
    }

    /// The parts of step 1 that need no click: switch the model on as soon as it
    /// has arrived, and notice a finished download the engine never lists. Starting
    /// the engine is SetupGuideModel's own (autoAdvanceFirstSetup), once a session.
    private func drive(_ state: FirstRunBrain) {
        if case .startingEngine = state {
            // The person's own oMLX hasn't answered. Time the wait in every case, so
            // Try again appears; start it once only during an unfinished first run.
            let steps = FirstRunBrain.whileConnecting(setupDone: setupDone,
                                                      connecting: setup.status?.usesOwnOmlx == true)
            if steps.startsOmlx { setup.startExistingOmlxOnce() }
            if steps.timesGrace, connectingSince == nil {
                connectingSince = Date()
                DispatchQueue.main.asyncAfter(deadline: .now() + FirstRunBrain.connectGrace + 0.1) {
                    connectGraceTick += 1    // redraw, so `stalled` sees the time pass
                }
            }
        }
        // The 30 s flag belongs to one wait: a later wait for the same model starts fresh.
        if case .waitingForEngine = state {} else { stuckDownload = nil; waitingSince = nil }
        guard FirstRunSetup.drivesModel(setupDone: setupDone) else { return }
        switch state {
        case .switching(let model, _) where appliedModel != model && setup.busy == nil:
            appliedModel = model
            // Atomic: applied only if the configuration is still the one this saw.
            Task { await setup.apply(model, expectedConfiguration: setup.status?.configurationToken) }
        case .ready where !testedOnce && !qaFixture && setup.busy == nil && setup.statusIsCurrent:
            // "Ready" only means the engine lists the model. One short question
            // proves it answers, and loads it while the person reads the rest, so
            // the first real question doesn't pay the cold load.
            testedOnce = true
            Task { await setup.test() }
        case .waitingForEngine(let model, _):
            if waitingSince == nil { waitingSince = Date() }
            DispatchQueue.main.asyncAfter(deadline: .now() + 30) {
                // An older wait's timer must not mark a newer wait stuck early.
                if case .waitingForEngine(let current, _) = brain, current == model,
                   let since = waitingSince, Date().timeIntervalSince(since) >= 29.5 { stuckDownload = model }
            }
        default:
            break
        }
    }

    // MARK: Chrome

    /// Pure step-completion check for the top progress bar (and unit tests).
    /// Finish (.access) never shows a green checkmark ahead of time on Steps 1–6.
    nonisolated static func isStepDone(_ s: Step, brainReady: Bool, testFailed: Bool,
                                       permissionsAllAnswered: Bool, hasGoogleAccount: Bool,
                                       knowYouFinished: Bool, tabsChosen: Bool,
                                       visitedTour: Bool, currentStep: Step) -> Bool {
        switch s {
        case .brain: return brainReady && !testFailed
        case .permissions: return permissionsAllAnswered
        case .google: return hasGoogleAccount
        case .knowYou: return knowYouFinished
        case .customize: return tabsChosen
        case .tour: return visitedTour && currentStep != .tour
        case .access: return false
        }
    }

    /// A step is ticked for what is true, not for having been passed: the model
    /// once Harbor can answer with it, permissions once every one has an answer,
    /// Google once an account is connected, About you once it was finished.
    private func isDone(_ s: Step) -> Bool {
        let _ = tabsChoiceVersion
        switch s {
        case .brain: return brain.isReady && !setupTestFailed
        case .permissions: return permissions.allAnswered
        case .google: return !google.status.accounts.isEmpty
        case .knowYou: return knowYouFinished
        case .customize: return WildcardTabs.wasChosen() || QuaysidePersonaStore.persona() != nil
        case .tour: return visitedTour && step != .tour
        case .access: return false
        }
    }

    /// Where the person is, as a picture: "Step 2 of 7" in words, then one bar per
    /// step under its name: gold for this one, mint once it is done, faint ahead.
    /// Each bar is a button to its step. The download's progress sits top right on
    /// every step, as a small pill that never blocks (item 5A: the first minute):
    /// a click opens its details, with Stop. `compactProgress` decides whether it shows.
    private var stepBar: some View {
        let progress = compactProgress
        return VStack(spacing: 14) {
            HStack(spacing: 10) {
                DaybreakMark(size: 22)
                Text("Setting up Harbor").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.textSecondary)
                Spacer(minLength: 8)
                if progress != nil {
                    // Redrawn every 5 s, so a download that stops moving says so on the pill itself.
                    TimelineView(.periodic(from: .now, by: 5)) { tick in
                        if let pill = downloadPill(stalled: progressWatch.stalled(at: tick.date)) {
                            OnboardingDownloadPill(pill: pill) { downloadDetails }
                        }
                    }
                    .fixedSize()
                    .padding(.trailing, 6)
                }
                Text("Step \(step.rawValue + 1) of \(Step.allCases.count)")
                    .font(.system(size: 12, weight: .semibold)).foregroundStyle(OnboardingPalette.gold)
                    .padding(.horizontal, 10).padding(.vertical, 4)
                    .background(Capsule().fill(OnboardingPalette.gold.opacity(0.12)))
            }
            HStack(spacing: 6) {
                ForEach(Step.allCases, id: \.self) { s in
                    let done = isDone(s)
                    Button { step = s } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            Capsule()
                                .fill(s == step ? OnboardingPalette.gold
                                      : done ? OnboardingPalette.mint : Color.white.opacity(0.14))
                                .frame(height: 5)
                            HStack(spacing: 4) {
                                if done && s != step {
                                    Image(systemName: "checkmark").font(.system(size: 9, weight: .bold))
                                        .accessibilityHidden(true)
                                }
                                Text(s.title)
                                    .font(.system(size: 12, weight: s == step ? .semibold : .regular))
                                    .lineLimit(1)
                            }
                            .foregroundStyle(s == step ? Theme.textPrimary : (done ? OnboardingPalette.mint : Theme.textMuted))
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("Go to \(s.title)")
                    .accessibilityLabel("Step \(s.rawValue + 1) of \(Step.allCases.count), \(s.title)")
                    .accessibilityValue(done ? "Done" : "")
                    .accessibilityAddTraits(s == step ? [.isSelected, .isHeader] : [])
                }
            }
        }
        // The window's title bar is see-through: its buttons sit over the top 28 pt.
        .padding(.horizontal, 32).padding(.top, 34).padding(.bottom, 14)
    }

    /// The download, in a word or two, for the pill on every step.
    private var compactProgress: String? {
        switch brain {
        case .downloading(_, _, let fraction, _, _, _): return "Downloading · \(Int(fraction * 100))%"
        case .waitingForEngine, .switching: return "Finishing…"
        case .ready: return FirstRunBrain.readyShort(testFailed: setupTestFailed)
        case .failed(_, _, _, let paused): return paused ? "Download stopped" : "Download failed"
        default: return nil
        }
    }

    /// The pill's words and ring, from the same brain as the cards.
    private func downloadPill(stalled: Bool) -> OnboardingDownloadPillText? {
        switch brain {
        case .downloading(_, _, let fraction, _, _, _):
            return .of(stage: stalled ? "stalled" : "downloading", fraction: fraction, testFailed: false)
        case .waitingForEngine, .switching: return .of(stage: "finishing", fraction: nil, testFailed: false)
        case .ready: return .of(stage: "ready", fraction: nil, testFailed: setupTestFailed)
        case .failed(_, _, _, let paused): return .of(stage: paused ? "stopped" : "failed", fraction: nil, testFailed: false)
        default: return nil
        }
    }

    /// Behind the pill: the model, its real numbers, and Stop or Resume.
    @ViewBuilder private var downloadDetails: some View {
        VStack(alignment: .leading, spacing: 8) {
            switch brain {
            case .downloading(let model, let label, let fraction, let done, let total, let left):
                Text("Downloading \(label)").font(.system(size: 14, weight: .semibold))
                ProgressView(value: fraction).tint(OnboardingPalette.mint)
                    .accessibilityLabel("Model download")
                    .accessibilityValue("\(Int(fraction * 100)) percent")
                TimelineView(.periodic(from: .now, by: 5)) { context in
                    if progressWatch.stalled(at: context.date) {
                        Text(String(format: "%.1f of %.1f GB", done, total) + " · No progress — check your connection")
                            .foregroundStyle(Theme.warn)
                    } else {
                        Text(FirstRunBrain.progressLine(doneGb: done, totalGb: total,
                                                        speed: activeDownload(model)?.speedText, secondsLeft: left))
                    }
                }
                .font(.system(size: 12).monospacedDigit()).foregroundStyle(Theme.textMuted)
                if let slept = notices.sleepLine(brain, downloads: setup.downloads) {
                    Text(slept).font(.system(size: 11)).foregroundStyle(Theme.textMuted)
                }
                Text(FirstRunSetup.whileDownloading).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Stop") {
                    OnboardingTimeline.record("download stopped")
                    Task { await setup.download(model, cancel: true) }
                }
                .buttonStyle(FirstRunButtonStyle())
                .disabled(setup.busy != nil)
                .help("Stops the download. Resume starts it again.")
            case .failed(let model, let label, let message, let paused):
                Text((paused ? "Download stopped" : "Download failed") + " · " + label).font(.system(size: 14, weight: .semibold))
                Text(message).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button(paused ? "Resume" : "Retry") { startDownload(model) }
                    .buttonStyle(FirstRunButtonStyle(primary: true))
                    .disabled(setup.busy != nil)
            case .ready(let label):
                Text(FirstRunBrain.readyTitle(label: label, testFailed: setupTestFailed)).font(.system(size: 14, weight: .semibold))
                // Not the tour's line: its Continue names a button only step 6 has.
                Text(setupTestFailed ? FirstRunBrain.readyTourDetail(testFailed: true) : "Harbor can answer now.")
                    .font(.system(size: 12)).foregroundStyle(Theme.textSecondary).fixedSize(horizontal: false, vertical: true)
            default:
                Text(compactProgress ?? "").font(.system(size: 14, weight: .semibold))
                Text("Downloaded. Getting it ready…").font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
            }
        }
    }

    private func go(_ s: Step?) { if let s { step = s } }

    /// About you is finished by the service's word (refreshed by Done), so the
    /// tick and the thank-you survive closing and reopening the window.
    private var knowYouFinished: Bool { knowYou.status.completed }

    /// True when the person has already granted Mail / Files & Folders access on this Mac.
    private var mailAccessEnabled: Bool {
        if permissions.state(.mail) == .allowed { return true }
        if probe.hasProbed { return probe.reading.outcomes[.mail] == .readable }
        return permissions.state(.fullDiskAccess) == .allowed
    }

    /// Reactive check for Your tabs' footer: switches to Continue the instant a persona
    /// or custom tab set is picked.
    private var hasTabChoice: Bool {
        let _ = tabsChoiceVersion
        return QuaysidePersonaStore.persona() != nil || WildcardTabs.wasChosen()
    }

    /// On How to use, hide the redundant footer ready status when the top strip
    /// already shows a green ready checkmark.
    private var showTourFooterStatus: Bool { !brain.isReady || setupTestFailed }

    private var footer: some View {
        HStack(spacing: 10) {
            switch step {
            case .brain:
                // The heading already says the model runs on this Mac; the footer
                // only says what is happening.
                if brain.isArriving {
                    Text("You can keep going while this downloads.")
                        .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                }
                Spacer()
                if brain.cardTakesReturn(stalled: stalled) {
                    // Return belongs to the card's button here (Download, Retry, Use,
                    // a stuck Try again), so it can't skip past the step Harbor can't
                    // answer without.
                    Button("Skip for now") { go(step.next) }
                        .buttonStyle(FirstRunButtonStyle())
                } else if case .unavailable = brain {
                    // The card carries the primary action (switch or detailed setup):
                    // never show two competing mint buttons.
                    Button("Skip for now") { go(step.next) }
                        .buttonStyle(FirstRunButtonStyle())
                } else {
                    Button("Continue") { go(step.next) }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                }
            case .permissions:
                Text(FirstRunPermissions.summary(permissions.states, messagesReadable: permissions.messagesReadable))
                    .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                Spacer()
                Button("Back") { go(step.previous) }.buttonStyle(FirstRunButtonStyle())
                Button("Continue") { go(step.next) }
                    .buttonStyle(FirstRunButtonStyle(primary: true))
                    .keyboardShortcut(.defaultAction)
            case .google:
                Text(mailAccessEnabled
                     ? "Optional: Mail on this Mac works without it"
                     : "Optional: you can connect Google later in Settings")
                    .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                Spacer()
                Button("Back") { go(step.previous) }.buttonStyle(FirstRunButtonStyle())
                if google.status.accounts.isEmpty {
                    // As weighty as Sign in with Google (also not primary), and Return takes it.
                    if mailAccessEnabled {
                        Button("Skip, use Mail on this Mac") { go(step.next) }
                            .buttonStyle(FirstRunButtonStyle())
                            .keyboardShortcut(.defaultAction)
                    } else {
                        Button("Skip for now") { go(step.next) }
                            .buttonStyle(FirstRunButtonStyle())
                            .keyboardShortcut(.defaultAction)
                    }
                } else {
                    Button("Continue") { go(step.next) }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                }
            case .knowYou:
                // The questions carry their own Continue (and Return); the window
                // only moves between steps, so it never takes Return from them.
                Text("Optional").font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                Spacer()
                Button("Back") { go(step.previous) }.buttonStyle(FirstRunButtonStyle())
                if knowYouFinished {
                    Button("Continue") { go(step.next) }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                } else {
                    Button("Skip for now") {
                        aboutYouDecided()
                        go(step.next)
                    }
                    .buttonStyle(FirstRunButtonStyle())
                    .help("Nothing more is saved. Type /about in Ask to answer these any time.")
                }
            case .customize:
                Text("Optional").font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                Spacer()
                Button("Back") { go(step.previous) }.buttonStyle(FirstRunButtonStyle())
                if !hasTabChoice {
                    Button("Skip for now") { go(step.next) }.buttonStyle(FirstRunButtonStyle())
                } else {
                    Button("Continue") { go(step.next) }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                }
            case .tour:
                if showTourFooterStatus { tourModelStatus }
                Spacer(minLength: 6)
                Button("Back") { go(step.previous) }.buttonStyle(FirstRunButtonStyle())
                Button("Continue") { go(step.next) }
                    .buttonStyle(FirstRunButtonStyle(primary: true))
                    .keyboardShortcut(.defaultAction)
            case .access:
                tourModelStatus
                Spacer(minLength: 6)
                Button("Back") { go(step.previous) }.buttonStyle(FirstRunButtonStyle())
                // Harbor opens only once it can answer (FirstRunSetup.gatesUse). Until
                // then the window can be put aside: setup stays unfinished, the
                // download goes on, and a notification says when Harbor is ready.
                if setup.status?.canAnswer == true {
                    Button("Done — open Harbor") {
                        OnboardingTimeline.record("setup done")
                        finish(nil)
                    }
                    .buttonStyle(FirstRunButtonStyle(primary: true))
                    .keyboardShortcut(.defaultAction)
                } else {
                    Button("Close for now") {
                        OnboardingTimeline.record("closed for now while the model downloads")
                        closeForNow()
                    }
                    .buttonStyle(FirstRunButtonStyle())
                    .help(FirstRunSetup.closeForNowHelp)
                }
            }
        }
        .padding(.horizontal, 32).padding(.vertical, 14)
    }

    /// A missed poll, said for this window: it has no Check again button (the
    /// shared model's wording names one), and it does try again by itself. While
    /// nothing has answered yet, the Starting Harbor card already says so.
    private var transientNote: String? {
        if setup.downloadError != nil {
            return "Harbor couldn't check the download just now. It tries again by itself."
        }
        if setup.refreshError != nil, setup.status != nil {
            return "Harbor didn't answer just now. This updates by itself."
        }
        return nil
    }

    /// Still inside the search for the person's own oMLX: nothing is said to have
    /// failed yet, including the error line of an automatic start.
    private var lookingForOmlx: Bool {
        guard case .startingEngine = brain else { return false }
        return setup.status?.usesOwnOmlx == true && stillLooking
    }

    /// Harbor's own step for this state stopped and needs the person's click.
    private var stalled: Bool {
        guard setup.busy == nil else { return false }
        switch brain {
        case .checking:
            _ = serviceSlowTick
            return FirstRunBrain.startNeedsClick(failure: startFailure, waited: Date().timeIntervalSince(openedAt))
        case .startingEngine:
            _ = connectGraceTick
            return FirstRunBrain.startStalled(
                autoStarted: setup.autoStartedEngine, failed: setup.messageIsError,
                ownOmlx: setup.status?.usesOwnOmlx == true,
                waited: connectingSince.map { Date().timeIntervalSince($0) } ?? 0)
        case .switching(let model, _): return appliedModel == model && setup.messageIsError
        case .waitingForEngine(let model, _): return stuckDownload == model
        default: return false
        }
    }

    /// The model, on the last step: a spinner only while it is really on its way,
    /// otherwise the one click that gets it going, so the step never waits on nothing.
    @ViewBuilder private var tourModelStatus: some View {
        switch brain.footer(stalled: stalled) {
        case .ready:
            if !setupTestFailed {
                Circle().fill(Theme.orb).frame(width: 9, height: 9).accessibilityHidden(true)
            }
            Text(FirstRunBrain.readyShort(testFailed: setupTestFailed))
                .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
        case .working(let text):
            ProgressView().controlSize(.small)
            Text(text).font(.system(size: 12)).foregroundStyle(Theme.textMuted).lineLimit(1)
        case .download:
            fetchButton("Download the model")
        case .retry:
            if case .waitingForEngine = brain { fetchButton("Download again") } else { fetchButton("Retry download") }
        case .tryAgain:
            if let model = brain.modelToUse {
                Button("Switch to the model") { Task { await setup.apply(model) } }
                    .buttonStyle(FirstRunButtonStyle())
                    .disabled(setup.busy != nil)
            } else {
                Button("Try again") { Task { await setup.startEngine() } }
                    .buttonStyle(FirstRunButtonStyle())
                    .disabled(setup.busy != nil)
            }
        case .detailedSetup:
            Button("Open detailed setup") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle())
        case .checkAgain:
            Text(FirstRunBrain.slowStartLine(failed: startFailure != nil))
                .font(.system(size: 12)).foregroundStyle(Theme.textMuted).lineLimit(1)
            checkAgainButton()
        }
    }

    /// When Harbor has been slow to come up, or its start failed: one click starts
    /// it again and then asks it once more. Nothing else restarts a Harbor that
    /// stopped while starting. `takesReturn` on step 1's card only: on the last
    /// step Return stays with Done.
    @ViewBuilder private func checkAgainButton(takesReturn: Bool = false) -> some View {
        let title = FirstRunBrain.startAgainTitle(failed: startFailure != nil, checking: setup.loading)
        let button = Button(title) { startAgainAndCheck() }
            .buttonStyle(FirstRunButtonStyle(primary: takesReturn))
            .disabled(setup.loading)
        if takesReturn { button.keyboardShortcut(.defaultAction) } else { button }
    }

    /// Starts Harbor again (a start already under way, or a Harbor that is only slow,
    /// is left alone), then asks it. A start that fails again says so again.
    private func startAgainAndCheck() {
        OnboardingTimeline.record("start retried")
        startFailure = nil
        restartHarbor()
        Task { await setup.refresh() }
    }

    /// Every Download, Retry, Resume and Download again goes through here, so the
    /// timeline sees each start.
    private func startDownload(_ model: String) {
        OnboardingTimeline.record("download started")
        stuckDownload = nil
        waitingSince = nil
        Task { await setup.download(model) }
    }

    /// The disk-space warning, wherever a click would start a download (the
    /// card's button or the last step's footer), not only before the first one.
    private var diskWarning: String? {
        guard brain.footer(stalled: stalled).fetches else { return nil }
        return FirstRunBrain.diskWarning(freeBytes: Self.freeBytes(), sizeGb: setup.status?.models.download?.sizeGb)
    }

    @ViewBuilder private var diskWarningLine: some View {
        if let warning = diskWarning {
            Text(warning).font(.system(size: 12)).foregroundStyle(Theme.warn).padding(.bottom, 4)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Step 1's Download or Retry. While the request to start it is in flight
    /// (up to a few minutes when the engine is starting too) it shows that,
    /// instead of a button that has merely gone grey.
    @ViewBuilder private func downloadButton(_ title: String, model: String) -> some View {
        if setup.busy == "Starting download…" {
            HStack(spacing: 6) {
                ProgressView().controlSize(.small)
                Text("Starting download…").font(.system(size: 12)).foregroundStyle(Theme.textMuted)
            }
        } else {
            Button(title) { startDownload(model) }
                .buttonStyle(FirstRunButtonStyle(primary: true))
                .keyboardShortcut(.defaultAction)
                .disabled(setup.busy != nil)
        }
    }

    /// Free space on the volume the engine keeps its models on (the home folder's).
    static func freeBytes() -> Int64? {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return try? home.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            .volumeAvailableCapacityForImportantUsage
    }

    @ViewBuilder private func fetchButton(_ title: String) -> some View {
        if let model = brain.modelToFetch {
            Button(title) { startDownload(model) }
                .buttonStyle(FirstRunButtonStyle())
                .disabled(setup.busy != nil)
        }
    }

    // MARK: Step 1: Model

    private var brainStep: some View {
        let remoteOnly = setup.status?.remoteOnly == true
        return VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 18) {
                DaybreakMark(size: 68).padding(.top, 2)
                OnboardingHeading(title: "Welcome to Harbor", subtitle: FirstRunBrain.welcomeSubtitle(remoteOnly: remoteOnly))
            }
            // What stays private, as three pictures instead of a paragraph (2026-12-17).
            HStack(alignment: .top, spacing: 10) {
                ForEach(Self.welcomePromises(remoteOnly: remoteOnly), id: \.title) { promise in
                    VStack(alignment: .leading, spacing: 6) {
                        Image(systemName: promise.icon).font(.system(size: 16, weight: .medium))
                            .foregroundStyle(OnboardingPalette.gold)
                            .frame(width: 34, height: 34)
                            .background(Circle().fill(OnboardingPalette.gold.opacity(0.12)))
                            .accessibilityHidden(true)
                        Text(promise.title).font(.system(size: 14, weight: .semibold))
                        Text(promise.line).font(.system(size: 12.5)).foregroundStyle(Theme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                    .background(RoundedRectangle(cornerRadius: 14).fill(OnboardingPalette.cardFill))
                    .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.hairline))
                    .accessibilityElement(children: .combine)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 12)
            if let hw = setup.status?.hardware {
                Label("Picked for your Mac: \(hw.chip)" + (hw.ramGb > 0 ? ", \(hw.ramGb) GB memory" : ""),
                      systemImage: "checkmark.seal")
                    .font(.system(size: 12.5)).foregroundStyle(Theme.textMuted).padding(.bottom, 8)
            }
            modelCard
            if skipOffered {
                // Item 5A: a clear way past the download, to the same settings as Settings › Models.
                Button {
                    OnboardingTimeline.record("skip local download")
                    skipChoice = .local
                } label: {
                    Label(OnboardingSkipDownload.button, systemImage: "arrow.uturn.right")
                }
                .buttonStyle(FirstRunButtonStyle())
                .help(OnboardingSkipDownload.help)
                .padding(.top, 4).padding(.bottom, 10)
            }
            if !remoteOnly {
                OnboardingSmartHybridCard(refreshes: !qaFixture)
                    .padding(.top, 2)
                    .padding(.bottom, 6)
            }
            // What Harbor keeps, where it goes and how to delete it, in full. Opens in the browser.
            HStack(spacing: 14) {
                Button {
                    NSWorkspace.shared.open(HarborLinks.privacyPolicy)
                } label: {
                    Label("Privacy policy", systemImage: "hand.raised")
                        .font(.system(size: 12.5)).foregroundStyle(Theme.textSecondary)
                }
                .buttonStyle(.plain)
                .help("Opens Harbor's privacy policy in your browser")
                .accessibilityHint("Opens Harbor's privacy policy in your browser")
                Text(Self.ageLine).font(.system(size: 12.5)).foregroundStyle(Theme.textMuted)
            }
            .padding(.top, 6)
            // The can't-set-this-up card may already be saying this very line.
            if let warning = setup.status?.models.warning, brain != .unavailable(warning) {
                Text(warning).font(.system(size: 12)).foregroundStyle(Theme.textSecondary).padding(.top, 4)
            }
            if case .unavailable = brain {} else {
                // Everything a first run needs is above. Other apps and the full
                // model list stay one disclosure away, so the detailed setup is
                // never a second setup surface by default.
                DisclosureGroup(isExpanded: $showAdvanced) {
                    VStack(alignment: .leading, spacing: 8) {
                        Text("Already use Ollama or LM Studio, or want a different model? The detailed setup "
                             + "connects another app or lists every model. This window steps aside while it is open.")
                            .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                        Button("Open detailed setup…") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle())
                    }
                    .padding(.top, 8)
                } label: {
                    Text("Advanced").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.textSecondary)
                }
                .padding(.top, 12)
            }
        }
    }

    /// Step 1's Skip local download, while there is still a download to skip.
    private var skipOffered: Bool {
        guard let status = setup.status else { return false }
        return OnboardingSkipDownload.offered(canAnswer: status.canAnswer, remoteOnly: status.remoteOnly == true,
                                              unsupportedMacos: status.isOlderMacosForBundledEngine)
    }

    @ViewBuilder private var modelCard: some View {
        switch brain {
        case .checking:
            if let failure = startFailure {
                // Harbor's own start stopped before it answered: the cause, and the one
                // click that starts it again.
                OnboardingCard(icon: "exclamationmark.triangle", title: FirstRunBrain.startFailedTitle, detail: failure) {
                    checkAgainButton(takesReturn: true)
                }
            } else {
                // Harbor's service is still starting: a cold first launch (bundle checks,
                // first imports) can take minutes, so say so and show the time. Past the
                // 3 minutes the notch allows too, it stops promising and offers a click.
                TimelineView(.periodic(from: openedAt, by: 5)) { context in
                    let elapsed = context.date.timeIntervalSince(openedAt)
                    // `stalled` too, so the card and the footer change over together
                    // (Return moves from the footer to Check again at that moment).
                    if stalled || FirstRunBrain.serviceSlow(waited: elapsed) {
                        OnboardingCard(icon: "hourglass", title: "Harbor is taking longer than usual to start",
                                       detail: "Choose Check again to give it another go, "
                                           + "or open the detailed setup to see what's going on.") {
                            HStack(spacing: 8) {
                                checkAgainButton(takesReturn: true)
                                Button("Open detailed setup") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle())
                            }
                        }
                    } else {
                        let waited = FirstRunBrain.waited(Int(elapsed))
                        OnboardingCard(icon: "hourglass", title: "Starting Harbor…",
                                       detail: "The first launch can take a few minutes." + (waited.map { " (\($0))" } ?? "")) {
                            ProgressView().controlSize(.small)
                        }
                    }
                }
            }
        case .startingEngine:
            let ownOmlx = setup.status?.usesOwnOmlx == true
            VStack(alignment: .leading, spacing: 6) {
                OnboardingCard(icon: "bolt", title: FirstRunBrain.startingTitle(ownOmlx: ownOmlx),
                               detail: ownOmlx ? FirstRunBrain.connectingDetail(setupDone: setupDone, stalled: stalled)
                                               : "It's built into Harbor, so there's nothing else to install.") {
                    if stalled {
                        HStack(spacing: 8) {
                            Button("Try again") {
                                // A fresh look: the person's oMLX gets the whole search window again.
                                if ownOmlx { connectingSince = nil }
                                Task { await setup.startEngine() }
                            }
                            .buttonStyle(FirstRunButtonStyle(primary: true))
                            .keyboardShortcut(.defaultAction)
                            if ownOmlx {
                                Button("Open detailed setup") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle())
                            }
                        }
                    } else {
                        ProgressView().controlSize(.small)
                    }
                }
                if ownOmlx, let status = setup.status, status.canSwitchToBuiltInEngine {
                    Button(SetupStatus.useBuiltInTitle) {
                        Task { await setup.switchToBuiltInEngine() }
                    }
                    .buttonStyle(FirstRunButtonStyle(tinted: true))
                    .disabled(setup.busy != nil)
                    .padding(.horizontal, 4).padding(.bottom, 6)
                }
            }
        case .unavailable(let reason):
            if let status = setup.status, status.isOlderMacosForBundledEngine {
                unsupportedMacosCard(status: status)
            } else if let status = setup.status, status.canSwitchToBuiltInEngine {
                VStack(alignment: .leading, spacing: 8) {
                    OnboardingCard(icon: "sparkles", title: SetupStatus.ownOmlxLabel, detail: reason) {
                        OnboardingPill(text: "External · port 8000")
                    }
                    HStack(spacing: 8) {
                        Button(SetupStatus.useBuiltInTitle) {
                            Task { await setup.switchToBuiltInEngine() }
                        }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                        .disabled(setup.busy != nil)
                        Button(SetupStatus.pickInOwnOmlxTitle) { openDetailedSetup() }
                            .buttonStyle(FirstRunButtonStyle())
                            .disabled(setup.busy != nil)
                    }
                    .padding(.horizontal, 4).padding(.bottom, 6)
                }
            } else {
                OnboardingCard(icon: "exclamationmark.triangle", title: "Harbor can't set this up on its own", detail: reason) {
                    Button("Open detailed setup") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle(primary: true))
                }
            }
        case .needsDownload(let model, let label, let size):
            OnboardingCard(icon: "arrow.down.circle", title: label + (size.map { String(format: " · %.1f GB", $0) } ?? ""),
                           detail: "Fast and private. It runs inside Harbor, so there's nothing else to install.") {
                HStack(spacing: 8) {
                    OnboardingPill(text: "Recommended")
                    downloadButton("Download", model: model)
                }
            }
        case .downloading(let model, let label, let fraction, let done, let total, let left):
            // Not a download screen (item 5A): the card and one quiet line, no progress bar;
            // the pill in the corner keeps the ring on every step, and the next steps (and
            // the Brief) don't wait. A stall, a sleeping Mac and Stop still say so here.
            VStack(alignment: .leading, spacing: 0) {
                OnboardingCard(icon: "arrow.down.circle", title: label + String(format: " · %.1f GB", total),
                               detail: FirstRunBrain.downloadingInCorner) {
                    Text("\(Int(fraction * 100))%").font(.system(size: 13, weight: .medium).monospacedDigit())
                        .foregroundStyle(Theme.textSecondary)
                        .accessibilityLabel("Model download")
                        .accessibilityValue("\(Int(fraction * 100)) percent")
                }
                if let slept = notices.sleepLine(brain, downloads: setup.downloads) {
                    Text(slept).font(.system(size: 11)).foregroundStyle(Theme.textMuted).padding(.bottom, 2)
                }
                HStack {
                    TimelineView(.periodic(from: .now, by: 5)) { context in
                        if progressWatch.stalled(at: context.date) {
                            Text(String(format: "%.1f of %.1f GB", done, total) + " · No progress — check your connection")
                                .foregroundStyle(Theme.warn)
                        } else {
                            Text(String(format: "%.1f of %.1f GB", done, total)
                                 + (FirstRunBrain.timeLeft(left).map { " · \($0)" } ?? ""))
                        }
                    }
                    Spacer()
                    // A cancel, not a pause: the transfer ends, and Resume starts it again.
                    Button("Stop") {
                        OnboardingTimeline.record("download stopped")
                        Task { await setup.download(model, cancel: true) }
                    }
                    .buttonStyle(.plain).foregroundStyle(Theme.textMuted)
                    .disabled(setup.busy != nil)
                    .help("Stops the download. Resume starts it again.")
                }
                .font(.system(size: 12).monospacedDigit()).foregroundStyle(Theme.textMuted)
                .padding(.top, 4).padding(.bottom, 10)
            }
        case .failed(let model, let label, let message, let paused):
            OnboardingCard(icon: "arrow.clockwise.circle", title: (paused ? "Download stopped" : "Download failed") + " · " + label,
                           detail: message) {
                VStack(alignment: .trailing, spacing: 6) {
                    downloadButton(paused ? "Resume" : "Retry", model: model)
                    // Retry alone can't fix these: the detailed setup links the model's page and the hf command.
                    if !paused, FirstRunBrain.needsAnotherRoute(setup.downloads.first { $0.model == model }?.reason) {
                        Button("Open detailed setup") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle())
                    }
                }
            }
        case .waitingForEngine(let model, let label):
            if stuckDownload == model {
                OnboardingCard(icon: "exclamationmark.triangle", title: label,
                               detail: "Downloaded, but Harbor can't find its files. Download it again to fix that.") {
                    Button("Download again") { startDownload(model) }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                        .disabled(setup.busy != nil)
                }
            } else {
                OnboardingCard(icon: "checkmark.circle", title: label, detail: "Downloaded. Getting it ready…") {
                    ProgressView().controlSize(.small)
                }
            }
        case .offered(let model, let label):
            OnboardingCard(icon: "checkmark.circle", title: label,
                           detail: "Found in your oMLX. Harbor can use it for chat, tools, coding and reasoning.") {
                Button("Use \(label)") { Task { await setup.apply(model) } }
                    .buttonStyle(FirstRunButtonStyle(primary: true))
                    .keyboardShortcut(.defaultAction)
                    .disabled(setup.busy != nil)
            }
        case .switching(let model, let label):
            if stalled {
                OnboardingCard(icon: "exclamationmark.triangle", title: label,
                               detail: (setup.status?.omlx.bundled == true ? "Downloaded" : "Found in your oMLX")
                                   + ", but Harbor couldn't switch over to it.") {
                    Button("Try again") { Task { await setup.apply(model) } }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                        .disabled(setup.busy != nil)
                }
            } else {
                OnboardingCard(icon: "checkmark.circle", title: label, detail: (setup.status?.omlx.bundled == true ? "Downloaded" : "Found in your oMLX")
                                   + ". Switching Harbor over to it…") {
                    ProgressView().controlSize(.small)
                }
            }
        case .ready(let label):
            // Ready only means the model is listed. Once its test question has failed,
            // the card says that instead, with the reason and Try again.
            OnboardingCard(icon: setupTestFailed ? "exclamationmark.triangle" : "checkmark.circle.fill",
                           title: FirstRunBrain.readyTitle(label: label, testFailed: setupTestFailed),
                           detail: setup.testing ? "Checking it answers…" : (setup.testResult ?? "Harbor can answer now.")) {
                if setup.testing {
                    ProgressView().controlSize(.small)
                } else if setup.testResult != nil && !setup.testPassed {
                    Button("Try again") { Task { await setup.test() } }.buttonStyle(FirstRunButtonStyle())
                } else {
                    OnboardingPill(text: "Ready")
                }
            }
        }
        diskWarningLine
        if setup.messageIsError, let message = setup.message, !lookingForOmlx {
            Text(message).font(.system(size: 12)).foregroundStyle(Theme.bad).padding(.top, 6)
        } else if let note = transientNote {
            Text(note).font(.system(size: 12)).foregroundStyle(Theme.textSecondary).padding(.top, 6)
        }
    }

    /// Guided 1-click fallback shown on Step 1 before any download when this Mac's
    /// macOS version is below the bundled engine's macOS requirement (e.g. macOS 15.6
    /// with a macOS 26.2+ bundled engine).
    @ViewBuilder
    private func unsupportedMacosCard(status: SetupStatus) -> some View {
        let detected = status.runningExternalLocalEngines
        VStack(alignment: .leading, spacing: 10) {
            OnboardingCard(icon: "desktopcomputer",
                           title: "Choose how Harbor runs on this Mac",
                           detail: status.unsupportedMacosSummary) {
                EmptyView()
            }
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    if let localApp = detected.first, let port = localApp.port,
                       let firstModel = localApp.modelIds?.first {
                        Button("1. Use \(localApp.label) (\(FirstRunBrain.plainLabel(firstModel)))") {
                            Task { await setup.connectExternal(port: port, model: firstModel, allRoles: true) }
                        }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .disabled(setup.busy != nil)
                    } else if let localApp = detected.first {
                        Button("1. Use \(localApp.label) on this Mac") { openDetailedSetup() }
                            .buttonStyle(FirstRunButtonStyle(primary: true))
                    } else {
                        Button("1. Use Ollama / LM Studio on this Mac") { openDetailedSetup() }
                            .buttonStyle(FirstRunButtonStyle(primary: true))
                    }
                    Button("Check for running app") {
                        Task { await setup.refresh() }
                    }
                    .buttonStyle(FirstRunButtonStyle())
                    .disabled(setup.busy != nil)
                }
                if !detected.isEmpty {
                    let names = detected.map { e in
                        e.models > 0 ? "\(e.label) (\(e.models) \(e.models == 1 ? "model" : "models"))" : e.label
                    }.joined(separator: ", ")
                    Text("Detected running on this Mac: \(names)")
                        .font(.system(size: 11)).foregroundStyle(Theme.textSecondary)
                } else {
                    Text("Start Ollama or LM Studio on this Mac and click Check for running app, or connect a cloud key below.")
                        .font(.system(size: 11)).foregroundStyle(Theme.textMuted)
                }
                HStack(spacing: 8) {
                    Button("2. Connect a cloud key") {
                        if HarborRouter.shared.handler != nil {
                            HarborRouter.shared.open(.settings)
                        } else {
                            openDetailedSetup()
                        }
                    }
                    .buttonStyle(FirstRunButtonStyle())
                    Button("Open detailed setup") { openDetailedSetup() }
                        .buttonStyle(FirstRunButtonStyle())
                }
            }
            .padding(.horizontal, 4)
        }
    }

    // MARK: Step 2: Permissions

    private var permissionsStep: some View {
        VStack(alignment: .leading, spacing: 0) {
            OnboardingHeading(title: "Let Harbor help with your day",
                              subtitle: "Turn on the ones you'd like. Harbor asks before it sends a message or an email for you.")
            // The three everyday apps as picture tiles, side by side (2026-12-17).
            HStack(alignment: .top, spacing: 12) {
                permissionRow(.calendar, icon: "calendar", title: "Calendar",
                              detail: FirstRunPermissions.eventKitDetail(
                                  .calendar, base: "Lets Harbor see your meetings, so it can plan your day around them.",
                                  state: permissions.state(.calendar), unanswered: permissions.unanswered[.calendar] == true,
                                  staleGrant: permissions.staleGrant.contains(.calendar),
                                  needsRelaunch: permissions.needsRelaunch.contains(.calendar)), tile: true)
                permissionRow(.reminders, icon: "checklist", title: "Reminders",
                              detail: FirstRunPermissions.eventKitDetail(
                                  .reminders, base: "Lets Harbor see what's due, and add reminders when you ask.",
                                  state: permissions.state(.reminders), unanswered: permissions.unanswered[.reminders] == true,
                                  staleGrant: permissions.staleGrant.contains(.reminders),
                                  needsRelaunch: permissions.needsRelaunch.contains(.reminders)), tile: true)
                permissionRow(.contacts, icon: "person.crop.circle", title: "Contacts",
                              detail: "Lets Harbor show people's names instead of phone numbers or email addresses.",
                              tile: true)
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 12)
            if OnboardingCalendarSyncCard.isShown(calendarAllowed: permissions.state(.calendar) == .allowed) {
                calendarSyncCard
            }
            // Right under Contacts (2026-12-07). macOS can't ask for it: the button opens
            // its System Settings page (Files & Folders on macOS 27.4+, Full Disk Access
            // earlier), and the row re-checks when Harbor is back in front.
            permissionRow(.fullDiskAccess, icon: "envelope.open", title: PrivacyNames.fullDiskAccess,
                          detail: PrivacyNames.usesFilesAndFolders
                              ? "Lets Harbor read Mail, Messages and Notes when closed. On macOS 27.4+, add just those folders in Files & Folders › Harbor (ⓘ) › + using the helper."
                              : OnboardingAccessPage.Row.fullDiskAccess.detail)
            if PrivacyNames.usesFilesAndFolders {
                if case .partial(let unreadable) = probe.state {
                    Text(AccessProbe.partialNote(unreadable))
                        .font(.system(size: 11.5)).foregroundStyle(Theme.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 4).padding(.bottom, 4)
                    ProtectedFolderInlineBar(stores: unreadable, compact: false, primaryHelperButton: false,
                                             useLiveTargets: true) {
                        let defaults = UserDefaults.standard
                        FirstRunSetup.expectRelaunch({ defaults.bool(forKey: $0) }, { defaults.set(true, forKey: $0) })
                    }
                    .padding(.horizontal, 4).padding(.bottom, 8)
                } else if permissions.state(.fullDiskAccess) != .allowed && permissions.state(.fullDiskAccess) != .notOnThisMac {
                    ProtectedFolderInlineBar(stores: AccessProbe.Store.allCases, compact: false, primaryHelperButton: false,
                                             useLiveTargets: true) {
                        let defaults = UserDefaults.standard
                        FirstRunSetup.expectRelaunch({ defaults.bool(forKey: $0) }, { defaults.set(true, forKey: $0) })
                    }
                    .padding(.horizontal, 4).padding(.bottom, 8)
                }
            }
            if showsReopenCard {
                // Back from System Settings with the switch not applied yet: the same card as on
                // Finish, in place of the Mail note so the step stays short.
                reopenCard
            } else if permissions.state(.fullDiskAccess) != .allowed {
                OnboardingNote(icon: "envelope", text: OnboardingAccessPage.appleMailOnlyShort)
                    .padding(.horizontal, 4).padding(.bottom, 12)
            }
            // Item 5A: once Calendar, Reminders or Mail is allowed, today's Brief right here,
            // read without the model while it downloads. Under Full Disk Access, so that row
            // (which Mail and Notes need) stays in view above it.
            if showsBrief {
                OnboardingBriefPreview(loader: brief, modelArriving: brainDownloading)
                    .padding(.bottom, 12)
            }
            launchAtLoginRow
            HStack(spacing: 10) {
                Text("Asked later, when needed:").font(.system(size: 12.5)).foregroundStyle(Theme.textMuted)
                    .fixedSize()
                OnboardingAskedLater(items: Self.askedLater)
            }
            .padding(.top, 2)
            Text("Skipped one? Choose Review next to Mac permissions in Harbor's Settings › Privacy, any time.")
                .font(.system(size: 12.5)).foregroundStyle(Theme.textMuted).padding(.top, 10)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Full Disk Access can be switched on from Your apps and from Finish, so both show this.
    private var showsReopenCard: Bool {
        probe.reopenPromptVisible && (permissions.state(.fullDiskAccess) != .allowed || probe.state.isPartial)
    }

    /// Back from System Settings and macOS still hasn't applied the switch: the one click that
    /// quits and reopens Harbor (AccessProbeMonitor). Setup comes back at the step the person
    /// was on (FirstRunSetup.resumeKey and stepKey).
    private var reopenCard: some View {
        OnboardingCard(icon: "arrow.clockwise", title: ReopenPrompt.title, detail: ReopenPrompt.detail) {
            HStack(spacing: 8) {
                Button("Not now") { probe.dismissPrompt() }.buttonStyle(FirstRunButtonStyle())
                Button(ReopenPrompt.button) { probe.reopenHarbor() }
                    .buttonStyle(FirstRunButtonStyle(primary: true))
            }
        }
    }

    /// What is asked only when a task first needs it, shown under the Your apps tiles. Pure.
    static var askedLater: [OnboardingAskedLater.Item] {
        [
            .init(icon: "mic", name: "Microphone", when: "When you first ask by voice"),
            .init(icon: "message", name: "Messages", when: "When you first send a text"),
            .init(icon: "bell", name: "Notifications", when: "When Harbor first has an alert"),
            .init(icon: "rectangle.dashed", name: "Screen Recording",
                  when: "Or \(PrivacyNames.accessibilityWithFormerName), when you ask about your screen or read school pages in Study"),
        ]
    }

    // MARK: The calendar card

    /// Asked once, right under Calendar once it is allowed: whether what Harbor plans for the
    /// person goes on their calendar. Off until Yes (OnboardingCalendarSyncCard).
    private var calendarSyncCard: some View {
        let phase = OnboardingCalendarSyncCard.phase(enabled: calendarSyncOn, declined: calendarSyncDeclined)
        return VStack(alignment: .leading, spacing: 0) {
            OnboardingCard(icon: OnboardingCalendarSyncCard.icon, title: OnboardingCalendarSyncCard.title,
                           detail: OnboardingCalendarSyncCard.detail) {
                HStack(spacing: 8) {
                    switch phase {
                    case .asking:
                        Button(OnboardingCalendarSyncCard.notNowTitle) {
                            calendarSyncDeclined = true
                            calendarSyncMessage = nil
                            DayCalendarSyncSettings.set(enabled: false, calendarID: nil)
                        }
                        .buttonStyle(FirstRunButtonStyle())
                        Button(OnboardingCalendarSyncCard.yesTitle) { answerCalendarSyncYes() }
                            .buttonStyle(FirstRunButtonStyle(primary: true))
                    case .on:
                        Label(OnboardingCalendarSyncCard.onLabel, systemImage: "checkmark")
                            .font(.system(size: 12)).foregroundStyle(OnboardingPalette.ok)
                    case .off:
                        Text(OnboardingCalendarSyncCard.offLabel).font(.system(size: 11.5)).foregroundStyle(Theme.textMuted)
                        Button(OnboardingCalendarSyncCard.turnOnTitle) { answerCalendarSyncYes() }
                            .buttonStyle(FirstRunButtonStyle())
                    }
                }
            }
            if phase != .off, !calendarSyncChoices.isEmpty {
                HStack(spacing: 8) {
                    Text(OnboardingCalendarSyncCard.pickerLabel).font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                    DayCalendarPickerMenu(choices: calendarSyncChoices, selection: Binding(
                        get: { calendarSyncSelection },
                        set: { id in
                            calendarSyncSelection = id
                            if calendarSyncOn { DayCalendarSyncSettings.set(enabled: true, calendarID: id) }
                        }))
                }
                .padding(.leading, 14).padding(.bottom, 9)
            }
            if let message = calendarSyncMessage {
                Text(message).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true).padding(.leading, 14).padding(.bottom, 9)
            }
        }
        .accessibilityElement(children: .contain)
        .task { loadCalendarSyncChoices() }
    }

    private func loadCalendarSyncChoices() {
        calendarSyncChoices = DayCalendarWriter.choices()
        calendarSyncSelection = DayCalendarChoices.selection(calendarSyncChoices, stored: DayCalendarSyncSettings.calendarID()) ?? ""
    }

    /// Yes: needs full Calendar access and a calendar that can be added to. Either missing, the card
    /// says so and stays off.
    private func answerCalendarSyncYes() {
        Task { @MainActor in
            let access = await DayCalendarWriter.ensureFullAccess()
            calendarSyncChoices = DayCalendarWriter.choices()
            let decision = OnboardingCalendarSyncCard.yes(hasFullAccess: access, choices: calendarSyncChoices,
                                                          selected: calendarSyncSelection.isEmpty ? nil : calendarSyncSelection)
            calendarSyncMessage = OnboardingCalendarSyncCard.message(for: decision)
            guard case .enable(let id) = decision else { return }
            calendarSyncSelection = id
            calendarSyncOn = true
            calendarSyncDeclined = false
            DayCalendarSyncSettings.set(enabled: true, calendarID: id)
        }
    }

    /// `tile`: drawn as one of a row of picture tiles (Your apps, 2026-12-17) instead of a
    /// full-width card. The same states, notes and buttons either way.
    private func permissionRow(_ item: FirstRunPermissions.Item, icon: String, title: String, detail: String,
                               tile: Bool = false) -> some View {
        let state = permissions.state(item)
        let label = FirstRunPermissions.label(item, state)
        // waiting → FirstRunPermissions.automationWaitingNote, then "couldn't ask", then a dropped grant.
        let note = FirstRunPermissions.rowNote(item, state, waiting: permissions.waiting.contains(item),
                                               notReached: permissions.notReached.contains(item),
                                               reset: permissions.resetItems.contains(item))
        let noted = note.map { detail + " " + $0 } ?? detail
        let detail = permissions.startOverFailed == item ? noted + " " + NotchPermissionPage.startOverFailed : noted
        return permissionFrame(item, icon: icon, title: title, detail: detail, label: label, tile: tile)
    }

    /// A permission's card, or its tile. In a tile the status and button sit side by
    /// side when they fit, else stacked, so a long button never squeezes.
    @ViewBuilder
    private func permissionFrame(_ item: FirstRunPermissions.Item, icon: String, title: String, detail: String,
                                 label: String, tile: Bool) -> some View {
        let beside = AnyLayout(HStackLayout(spacing: 8))
        if tile {
            OnboardingTile(icon: icon, tint: Self.tileTint(item), title: title, detail: detail) {
                ViewThatFits(in: .horizontal) {
                    permissionControls(item, title: title, label: label, layout: beside)
                    permissionControls(item, title: title, label: label,
                                       layout: AnyLayout(VStackLayout(alignment: .leading, spacing: 6)))
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityValue(label)
        } else {
            OnboardingCard(icon: icon, title: title, detail: detail) {
                permissionControls(item, title: title, label: label, layout: beside)
            }
            .accessibilityElement(children: .contain)
            .accessibilityValue(label)
        }
    }

    /// A permission's status and its one button, for the state macOS reports now.
    private func permissionControls(_ item: FirstRunPermissions.Item, title: String, label: String,
                                    layout: AnyLayout) -> some View {
        let state = permissions.state(item)
        return layout {
            switch state {
            case .allowed:
                if item == .fullDiskAccess, case .partial(let unreadable) = probe.state, PrivacyNames.usesFilesAndFolders {
                    Label(probe.reading.partialSummary ?? "Some folders allowed", systemImage: "exclamationmark.circle")
                        .font(.system(size: 12, weight: .medium)).foregroundStyle(OnboardingPalette.gold)
                    Button("Add remaining") { Task { await permissions.request(.fullDiskAccess) } }
                        .buttonStyle(FirstRunButtonStyle())
                        .accessibilityLabel("Open System Settings to add \(unreadable.map(\.label).joined(separator: ", "))")
                } else {
                    Label(label, systemImage: "checkmark").font(.system(size: 12)).foregroundStyle(OnboardingPalette.ok)
                }
            case .checking:
                ProgressView().controlSize(.small)
            case .notOnThisMac:
                Text(label).font(.system(size: 12)).foregroundStyle(Theme.textMuted)
            case .notAllowed:
                Text(label).font(.system(size: 11.5)).foregroundStyle(Theme.warn)
                Button("Open System Settings") {
                    if FirstRunPermissions.settingsThroughRequest(item) { Task { await permissions.request(item) } }
                    else { Permissions.openSettingsPane(Self.settingsPane(item)) }
                }
                .buttonStyle(FirstRunButtonStyle())
                .accessibilityLabel("Open System Settings for \(title)")
            case .notAsked where permissions.staleGrant.contains(item):
                // macOS's yes reached an older copy of Harbor: Allow can't change that.
                Text(label).font(.system(size: 11.5)).foregroundStyle(Theme.textMuted)
                Button(NotchPermissionPage.startOverTitle) { permissions.startOver(item) }
                    .buttonStyle(FirstRunButtonStyle(tinted: true))
                    .accessibilityLabel("Start over for \(title)")
            case .notAsked:
                Text(label).font(.system(size: 11.5)).foregroundStyle(Theme.textMuted)
                Button(FirstRunPermissions.allowTitle(item, asking: permissions.asking.contains(item),
                                                      waiting: permissions.waiting.contains(item))) {
                    Task { await permissions.request(item) }
                }
                .buttonStyle(FirstRunButtonStyle(tinted: true))
                .disabled(permissions.asking.contains(item))
                .accessibilityLabel(item == .fullDiskAccess ? "Open System Settings for \(title)"
                                    : permissions.waiting.contains(item) ? "Ask again for \(title)" : "Allow \(title)")
            }
        }
    }

    /// Each app's tile in a colour close to the app's own, so it is known at a glance.
    static func tileTint(_ item: FirstRunPermissions.Item) -> Color {
        switch item {
        case .calendar: return Color(red: 1.0, green: 0.52, blue: 0.47)
        case .reminders: return OnboardingPalette.gold
        case .contacts: return Color(red: 0.78, green: 0.70, blue: 0.60)
        default: return OnboardingPalette.mint
        }
    }

    /// VoiceOver hears the moments that matter without hunting for them: the
    /// model ready, or its download stopping.
    private func announce(_ state: FirstRunBrain) {
        let text: String
        switch state {
        case .ready(let label): text = FirstRunBrain.readyTitle(label: label, testFailed: setupTestFailed)
        case .failed(_, _, _, let paused): text = paused ? "Download stopped" : "Download failed"
        case .unavailable: text = "Harbor can't set this up on its own"
        default: return
        }
        NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                             userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
    }

    /// The moments a stuck setup is told apart by (OnboardingTimeline): event names only.
    private func record(_ state: FirstRunBrain) {
        switch state {
        case .ready: OnboardingTimeline.record("model ready")
        case .failed(_, _, _, let paused): if !paused { OnboardingTimeline.record("download failed") }
        case .unavailable: OnboardingTimeline.record("model unavailable")
        default: break
        }
    }

    /// Where to change a permission that was turned down.
    /// Each row's own page, by the current System Settings anchors (the ones the Brief's
    /// fix links and Full Disk Access already used); Notifications opens Harbor's own entry.
    static func settingsPane(_ item: FirstRunPermissions.Item) -> String {
        let base = "com.apple.settings.PrivacySecurity.extension?"
        switch item {
        case .calendar: return base + "Privacy_Calendars"
        case .reminders: return base + "Privacy_Reminders"
        case .mail, .messages: return base + "Privacy_Automation"
        case .fullDiskAccess: return Permissions.fullDiskAccessPane
        case .contacts: return base + "Privacy_Contacts"
        case .notifications:
            return "com.apple.Notifications-Settings.extension?id=" + (Bundle.main.bundleIdentifier ?? "com.harbor.assistant")
        case .screenRecording: return base + "Privacy_ScreenCapture"
        case .accessibility: return PrivacyNames.accessibilityPane
        }
    }

    // MARK: Last step: Get more from Harbor

    /// Full Disk Access first and largest, with a mark that turns on by itself once
    /// it is granted (the Permissions poll, started when this step opens), then the
    /// two optional Automation rows. Nothing here is needed to finish.
    /// The person's own prompts once the service has some, else the general ones. Pure.
    nonisolated static func tryPrompts(personal: [String]?, general: [String]) -> [String] {
        guard let personal, !personal.isEmpty else { return general }
        return Array(personal.prefix(4))
    }

    private var accessStep: some View {
        let fda = permissions.state(.fullDiskAccess)
        let allFoldersAllowed = fda == .allowed && !probe.state.isPartial
        return VStack(alignment: .leading, spacing: 0) {
            OnboardingHeading(
                title: allFoldersAllowed ? "You're all set" : OnboardingAccessPage.title,
                subtitle: allFoldersAllowed
                    ? "Harbor is ready to help with your Mac. Pick a prompt below or open Harbor now."
                    : OnboardingAccessPage.subtitle)
            ForEach(OnboardingAccessPage.order, id: \.self) { row in
                if row == .fullDiskAccess {
                    let folderDetail: String = {
                        if allFoldersAllowed {
                            return "Harbor can read Mail, Messages, and Notes."
                        }
                        return PrivacyNames.usesFilesAndFolders
                            ? row.detail + " On macOS 27.4+, add just Messages, Mail, or Notes in Files & Folders › Harbor (ⓘ) › + using the floating helper (no Full Disk Access needed)."
                            : row.detail
                    }()
                    OnboardingCard(icon: "envelope.open",
                                   title: PrivacyNames.usesFilesAndFolders ? "Files & Folders" : row.title,
                                   detail: folderDetail) {
                        if fda == .allowed {
                            if case .partial(let unreadable) = probe.state, PrivacyNames.usesFilesAndFolders {
                                HStack(spacing: 8) {
                                    Label(probe.reading.partialSummary ?? "Some folders allowed",
                                          systemImage: "exclamationmark.circle")
                                        .font(.system(size: 12, weight: .medium)).foregroundStyle(OnboardingPalette.gold)
                                    Button("Add remaining") { Task { await permissions.request(.fullDiskAccess) } }
                                        .buttonStyle(FirstRunButtonStyle())
                                        .accessibilityLabel("Open System Settings to add \(unreadable.map(\.label).joined(separator: ", "))")
                                }
                            } else {
                                Label(OnboardingAccessPage.grantedLabel, systemImage: "checkmark.circle.fill")
                                    .font(.system(size: 13.5, weight: .semibold)).foregroundStyle(OnboardingPalette.ok)
                            }
                        } else if fda == .notOnThisMac {
                            Text("Not needed").font(.system(size: 13)).foregroundStyle(Theme.textMuted)
                        } else {
                            Button(OnboardingAccessPage.openSettingsTitle) { Task { await permissions.request(.fullDiskAccess) } }
                                .buttonStyle(FirstRunButtonStyle(primary: true))
                                .accessibilityLabel("Open System Settings for \(PrivacyNames.fullDiskAccess)")
                        }
                    }
                    .accessibilityElement(children: .contain)
                    .accessibilityValue(fda == .allowed ? OnboardingAccessPage.grantedLabel : OnboardingAccessPage.notGrantedLabel)
                    if PrivacyNames.usesFilesAndFolders {
                        if case .partial(let unreadable) = probe.state {
                            Text(AccessProbe.partialNote(unreadable))
                                .font(.system(size: 11.5)).foregroundStyle(Theme.textMuted)
                                .fixedSize(horizontal: false, vertical: true)
                                .padding(.horizontal, 4).padding(.bottom, 4)
                            ProtectedFolderInlineBar(stores: unreadable, compact: false, primaryHelperButton: false,
                                                     useLiveTargets: true) {
                                let defaults = UserDefaults.standard
                                FirstRunSetup.expectRelaunch({ defaults.bool(forKey: $0) }, { defaults.set(true, forKey: $0) })
                            }
                            .padding(.horizontal, 4).padding(.bottom, 8)
                        } else if fda != .allowed && fda != .notOnThisMac {
                            ProtectedFolderInlineBar(stores: AccessProbe.Store.allCases, compact: false, primaryHelperButton: false,
                                                     useLiveTargets: true) {
                                let defaults = UserDefaults.standard
                                FirstRunSetup.expectRelaunch({ defaults.bool(forKey: $0) }, { defaults.set(true, forKey: $0) })
                            }
                            .padding(.horizontal, 4).padding(.bottom, 8)
                        }
                    }
                    if showsReopenCard {
                        reopenCard
                    } else if fda != .allowed && fda != .notOnThisMac {
                        // Where to click, as a picture, then what to expect after.
                        HStack(alignment: .top, spacing: 20) {
                            SystemSettingsHint()
                            OnboardingNote(icon: "arrow.clockwise", text: FirstRunPermissions.fullDiskAccessRelaunchNote)
                                .padding(.top, 6)
                        }
                        .padding(12)
                        .background(RoundedRectangle(cornerRadius: 14).fill(Color.white.opacity(0.025)))
                        .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.hairline, style: StrokeStyle(lineWidth: 1, dash: [4, 3])))
                        .padding(.bottom, 12)
                    }
                    // The other two are other ways in, for people who want them: folded away,
                    // so the page is about Full Disk Access and the first question.
                    DisclosureGroup(isExpanded: $showOtherWays) {
                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(OnboardingAccessPage.order.filter { !OnboardingAccessPage.isProminent($0) }, id: \.self) { other in
                                let item: FirstRunPermissions.Item = other == .messagesAutomation ? .messages : .mail
                                permissionRow(item, icon: other == .messagesAutomation ? "message" : "envelope",
                                              title: other.title, detail: other.detail)
                            }
                        }
                        .padding(.top, 8)
                    } label: {
                        Text(OnboardingAccessPage.optionalHeading + ": " + OnboardingAccessPage.order
                            .filter { !OnboardingAccessPage.isProminent($0) }.map(\.title).joined(separator: ", "))
                            .font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.textSecondary)
                    }
                    .padding(.bottom, 14)
                }
            }
            // Last thing setup shows, so a click ends setup with nothing skipped (2026-11-23).
            // Until Harbor can answer, a prompt would only leave a question it can't
            // send, and it must not end setup either.
            let canAnswer = setup.status?.canAnswer == true
            VStack(alignment: .leading, spacing: 8) {
                // Heading and how-to on one line, so the page fits a 13-inch screen.
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text("Try asking").font(.system(size: 15, weight: .semibold))
                    if !canAnswer {
                        Text("These work once the model is ready.")
                            .font(.system(size: 13)).foregroundStyle(Theme.textMuted)
                    }
                }
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 8) {
                    // Two, side by side (2026-12-18: the page had too much on it).
                    ForEach(Self.tryPrompts(personal: askSuggestions.prompts, general: OnboardingPrompts.prompts(live)).prefix(2), id: \.self) { prompt in
                        Button {
                            guard canAnswer else { return }
                            OnboardingTimeline.record("try asking")
                            finish(prompt)
                        } label: {
                            HStack(spacing: 8) {
                                Image(systemName: "text.bubble").foregroundStyle(OnboardingPalette.mint).accessibilityHidden(true)
                                Text("“\(prompt)”")
                                    .lineLimit(2).multilineTextAlignment(.leading)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .font(.system(size: 13.5)).foregroundStyle(Theme.textPrimary)
                            .padding(.horizontal, 12).padding(.vertical, 8)
                            .background(RoundedRectangle(cornerRadius: 10).fill(OnboardingPalette.cardFill))
                            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.hairline))
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .disabled(!canAnswer)
                        .opacity(canAnswer ? 1 : 0.5)
                        .help(canAnswer ? "Opens Ask with this typed in, ready to send" : "Works once the model is ready")
                        .accessibilityLabel("Try asking: \(prompt)")
                        .accessibilityHint(canAnswer ? "Opens Ask with this typed in. It isn't sent until you press Return."
                                                     : "Works once the model is ready.")
                    }
                }
                // A slow first answer is the model loading, not Ask failing (2026-12-17).
                OnboardingNote(icon: "hourglass", text: OnboardingAccessPage.firstAnswerLine)
                    .padding(.top, 4)
            }
        }
        // The person's own prompts are built from what Harbor has read so far (AskSuggestionsStore).
        .task { if !qaFixture { await askSuggestions.refresh() } }
    }

    // MARK: Step 4: Getting to know you

    @ViewBuilder private var knowYouStep: some View {
        if knowYouFinished {
            VStack(alignment: .leading, spacing: 0) {
                OnboardingHeading(title: knowYou.savedName.isEmpty ? "Thank you" : "Thank you, \(knowYou.savedName)",
                                  subtitle: "Harbor will put your answers to work. To change or erase any of them, "
                                      + "open About you in the Harbor window's Memory, or type /about in Ask.")
                Label(knowYou.status.whereItLives, systemImage: knowYou.status.localOnly ? "lock.fill" : "cloud")
                    .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
            }
        } else {
            VStack(alignment: .leading, spacing: 0) {
                OnboardingHeading(title: "About you",
                                  subtitle: "Four quick questions, all optional. Each answer is saved when you continue.")
                KnowYouView(model: knowYou, inWindow: true)
            }
        }
    }

    // MARK: Step 5: How to use

    /// What can be read right now, for the prompts.
    private var live: OnboardingLiveSources {
        let mailFolder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Mail").path
        let mailReadableByProbe: Bool = {
            if probe.hasProbed { return probe.reading.outcomes[.mail] == .readable }
            return permissions.state(.fullDiskAccess) == .allowed && FileManager.default.fileExists(atPath: mailFolder)
        }()
        let connected = google.status.accounts.filter { $0.state == .connected }
        return OnboardingLiveSources(
            calendar: permissions.state(.calendar) == .allowed,
            mail: permissions.state(.mail) == .allowed || mailReadableByProbe,
            google: !connected.isEmpty,
            googleCalendar: connected.contains { $0.calendar == true })
    }

    private var tourStep: some View {
        VStack(alignment: .leading, spacing: 0) {
            // The download first: until it is done Harbor can't open, so how far along
            // it is matters more than anything else on this step.
            tourDownload
            // One column, top to bottom (2026-12-18, the owner: two columns left the page
            // crammed at the top and empty below): how to open Harbor with a picture of
            // where it lives, then the three parts to use, as tiles.
            HStack(alignment: .center, spacing: 20) {
                // How to open Harbor, its shortcut on a keycap (0.2.2, the owner's ask).
                openHarborHeader
                    .frame(width: 260, alignment: .leading)
                NotchLocationIllustration(style: display.layout.style, height: 100)
            }
            .padding(.bottom, 18)
            HStack(alignment: .firstTextBaseline) {
                Text("How to use").font(.system(size: 17, weight: .semibold))
                    .accessibilityAddTraits(.isHeader)
                Spacer()
                // The extras (Remembers, Voice, Private) and sample cards, one click away.
                Button {
                    showExample = true
                } label: {
                    Label("More about Harbor", systemImage: "sparkles")
                }
                .buttonStyle(FirstRunButtonStyle())
                .popover(isPresented: $showExample, arrowEdge: .top) { moreAboutHarbor }
            }
            .padding(.bottom, 10)
            // The header already says how to open Harbor, so the parts start at Ask.
            // Ask, Brief and Day only: Meet and Study were offered on Your tabs (2026-12-18).
            HStack(alignment: .top, spacing: 12) {
                ForEach(Array(Self.howToSteps(askKeyRegistered: askKeyRegistered, voiceKeyRegistered: voiceKeyRegistered,
                                              style: display.layout.style).dropFirst().prefix(3).enumerated()), id: \.offset) { _, step in
                    OnboardingTile(icon: Self.howToIcon(step.title), title: step.title, detail: step.line) { EmptyView() }
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 18)
            // Two settings that start on, said plainly at first run, side by side.
            HStack(alignment: .top, spacing: 20) {
                OnboardingNote(icon: "bolt.shield", text: Self.fullAccessLine, tint: OnboardingPalette.mint)
                    .frame(maxWidth: .infinity, alignment: .topLeading)
                OnboardingNote(icon: "list.bullet.clipboard", text: Self.useLogLine, tint: OnboardingPalette.mint)
                    .frame(maxWidth: .infinity, alignment: .topLeading)
            }
        }
    }

    /// Behind How to use's More about Harbor button (2026-12-18, the owner: the step had too
    /// much on it): where else Harbor is, what it does beside its tabs, and sample cards.
    private var moreAboutHarbor: some View {
        VStack(alignment: .leading, spacing: 0) {
            // Where else Harbor is (the menu bar icon, right-click for Settings).
            Text(Self.findLine(display.layout.style)).font(.system(size: 13)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            ForEach(Self.helpsYourDay.filter { !Self.stepTitles.contains($0.title) }, id: \.title) { item in
                helpRow(icon: item.icon, title: item.title,
                        line: Self.privacyLine(title: item.title, remoteOnly: setup.status?.remoteOnly == true)
                            ?? Self.helpLine(title: item.title, line: item.line,
                                             voiceKeyRegistered: voiceKeyRegistered))
            }
            OnboardingTourView().padding(.top, 14)
        }
        .padding(18)
        .frame(width: 560)
        .background(OnboardingBackdrop())
        .preferredColorScheme(.dark)
    }

    /// One of the things Harbor does beside its tabs (Remembers, Voice, Private): an
    /// icon and two lines, lighter than a card so the step fits.
    private func helpRow(icon: String, title: String, line: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: icon).font(.system(size: 13, weight: .medium)).foregroundStyle(OnboardingPalette.mint)
                .frame(width: 28, height: 28)
                .background(RoundedRectangle(cornerRadius: 8).fill(OnboardingPalette.tileFill))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 13, weight: .semibold))
                Text(line).font(.system(size: 12.5)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.top, 8)
        .accessibilityElement(children: .combine)
    }

    /// The top of How to use: Harbor's shortcut on a keycap (the one set in Settings ›
    /// General), or, when another app holds it, where to click instead.
    private var openHarborHeader: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .center, spacing: 10) {
                Text("Open Harbor").font(.system(size: 20, weight: .semibold)).accessibilityAddTraits(.isHeader)
                // Always the key in use: the person's, or the default Harbor picked at launch.
                OnboardingKeycap(text: AskShortcut.stored().display)
            }
            if let note = AskShortcut.keycapNote(registered: askKeyRegistered, fallback: AskShortcutCenter.shared.fallbackNote) {
                Text(note).font(.system(size: 13)).foregroundStyle(askKeyRegistered ? Theme.textSecondary : Theme.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let tryIt = Self.shortcutTry(registered: askKeyRegistered, pressed: askKeyPressed) {
                Label(tryIt, systemImage: askKeyPressed ? "checkmark.circle.fill" : "keyboard")
                    .font(.system(size: 13))
                    .foregroundStyle(askKeyPressed ? OnboardingPalette.ok : Theme.textSecondary)
                    .accessibilityElement(children: .combine)
            }
        }
        .padding(.top, 6)
    }

    /// The picture on each How to use tile.
    static func howToIcon(_ title: String) -> String {
        switch title {
        case "Ask": return "text.bubble"
        case "Brief": return "sun.horizon"
        case "Day": return "calendar.day.timeline.left"
        case "Meet": return "person.2"
        case "Study": return "graduationcap"
        default: return "sparkles"
        }
    }

    /// Why the window just came forward, for a short while after a held-back click.
    @ViewBuilder private var heldBackLine: some View {
        if let at = heldBackAt {
            TimelineView(.periodic(from: at, by: 1)) { context in
                if context.date.timeIntervalSince(at) < FirstRunSetup.heldBackShownFor {
                    Label(FirstRunSetup.heldBackLine(brain.footer(stalled: stalled), startFailed: startFailure != nil),
                          systemImage: "hourglass")
                        .font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(RoundedRectangle(cornerRadius: 8).fill(Theme.chipFill))
                        .padding(.horizontal, 40).padding(.top, 14)
                        .accessibilityElement(children: .combine)
                }
            }
        }
    }

    /// The top of How to use: the model's download with its real numbers, or
    /// what it is doing instead, or the one click that gets it going.
    @ViewBuilder private var tourDownload: some View {
        VStack(alignment: .leading, spacing: 0) {
            switch brain {
            case .downloading(let model, let label, let fraction, let done, let total, let left):
                OnboardingCard(icon: "arrow.down.circle", title: "Downloading \(label)",
                               detail: FirstRunSetup.whileDownloading) {
                    Text("\(Int(fraction * 100))%").font(.system(size: 13, weight: .medium).monospacedDigit())
                        .foregroundStyle(Theme.textSecondary)
                }
                ProgressView(value: fraction).tint(OnboardingPalette.mint)
                    .accessibilityLabel("Model download")
                    .accessibilityValue("\(Int(fraction * 100)) percent")
                TimelineView(.periodic(from: .now, by: 5)) { context in
                    HStack {
                        if progressWatch.stalled(at: context.date) {
                            Text(String(format: "%.1f of %.1f GB", done, total) + " · No progress — check your connection")
                                .foregroundStyle(Theme.warn)
                        } else {
                            Text(FirstRunBrain.progressLine(doneGb: done, totalGb: total,
                                                            speed: activeDownload(model)?.speedText, secondsLeft: left))
                        }
                        Spacer()
                        Button("Stop") {
                            OnboardingTimeline.record("download stopped")
                            Task { await setup.download(model, cancel: true) }
                        }
                        .buttonStyle(.plain).foregroundStyle(Theme.textMuted)
                        .disabled(setup.busy != nil)
                        .help("Stops the download. Resume starts it again.")
                    }
                    .font(.system(size: 12).monospacedDigit()).foregroundStyle(Theme.textMuted)
                .padding(.top, 4).padding(.bottom, 10)
                }
                if let slept = notices.sleepLine(brain, downloads: setup.downloads) {
                    Text(slept).font(.system(size: 11)).foregroundStyle(Theme.textMuted).padding(.top, 2)
                }
            case .ready(let label) where !setupTestFailed:
                // Ready: one line, so the step's room goes to how to use Harbor.
                HStack(spacing: 8) {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(OnboardingPalette.ok).accessibilityHidden(true)
                    Text(FirstRunBrain.readyTitle(label: label, testFailed: false)).font(.system(size: 13.5, weight: .semibold))
                    Text(FirstRunBrain.readyTourDetail(testFailed: false)).font(.system(size: 13)).foregroundStyle(Theme.textSecondary)
                }
                .accessibilityElement(children: .combine)
            case .ready(let label):
                OnboardingCard(icon: "exclamationmark.triangle",
                               title: FirstRunBrain.readyTitle(label: label, testFailed: setupTestFailed),
                               detail: FirstRunBrain.readyTourDetail(testFailed: setupTestFailed)) {
                    EmptyView()
                }
            default:
                // Not downloading: whatever the footer offers (Download, Retry, a
                // spinner while the engine starts) belongs up here as well.
                OnboardingCard(icon: "arrow.down.circle", title: FirstRunSetup.notDownloadingTitle(brain.footer(stalled: stalled)),
                               detail: FirstRunSetup.whileDownloading) {
                    HStack(spacing: 8) { tourModelStatus }
                }
            }
            diskWarningLine
        }
        .padding(.bottom, 14)
    }

    /// The engine's own task for the model being fetched, for its speed.
    private func activeDownload(_ model: String) -> SetupGuideModel.DownloadTask? {
        setup.downloads.first { $0.model == model && $0.active }
    }

    /// The line under the download card's heading on How to use.
    nonisolated static let purposeLine = "Harbor is a quiet helper that lives on your Mac. It looks over your mail, calendar, "
        + "reminders and notes, and helps you see what matters today, so less slips through the cracks."

    /// How to use, in order: open it, then each tab on this Mac's strip (Ask, Brief, Day,
    /// then any wildcard such as Ideate), each saying what it does. Pure.
    static func howToSteps(askKeyRegistered: Bool, voiceKeyRegistered: Bool, style: SurfaceLayout.Style,
                           strip: [NotchTab] = NotchTab.strip, keys: AskShortcut = .stored()) -> [(title: String, line: String)] {
        let place = style == .notch ? "hover or click the notch" : "hover the top centre of your screen"
        let open = askKeyRegistered ? "Press \(keys.display), or \(place)." : place.prefix(1).uppercased() + place.dropFirst() + "."
        var steps: [(title: String, line: String)] = [("Open Harbor", String(open))]
        for (tab, line) in tabLines(for: strip) {
            if tab == "Ask" {
                let voice = voiceKeyRegistered ? keys.voice.map { " (or \($0.display) to talk)" } ?? "" : ""
                steps.append((tab, "Type or speak\(voice). Harbor answers, and acts for you when you ask."))
            } else {
                steps.append((tab, line))
            }
        }
        return steps
    }

    /// The cards the steps already cover.
    static let stepTitles: Set<String> = ["Brief", "Day", "Ask"]

    /// How Harbor helps a day, one card each, in the order a morning meets them.
    nonisolated static let helpsYourDay: [(icon: String, title: String, line: String)] = [
        ("sun.horizon", "Brief", "Each morning, what needs you today: replies you owe, things due, and what's coming up."),
        ("calendar.day.timeline.left", "Day", "Your meetings and to-dos in time order, so you can see the shape of your day."),
        ("text.bubble", "Ask", "Ask anything, like \u{201C}what did Sam say about Friday?\u{201D} or \u{201C}remind me to call Mum at 6\u{201D}."),
        ("brain", "Remembers for you", "It slowly learns the people and plans in your mail, and the facts you tell it. "
            + "You can see and remove anything in Memory."),
        ("waveform", voiceTitle, voiceLine(registered: true)),
        ("lock.shield", privacyTitle, "Harbor's model runs on this Mac, so what it reads stays here "
            + "unless you choose a cloud model in Settings."),
    ]

    nonisolated static let privacyTitle = "Private by design"

    /// The "Private by design" card's line when Harbor answers with a model that isn't
    /// on this Mac (a remote-only setup, as welcomeSubtitle knows it); nil for every
    /// other card and for a local setup, which keep their own line.
    nonisolated static func privacyLine(title: String, remoteOnly: Bool) -> String? {
        guard remoteOnly, title == privacyTitle else { return nil }
        return "Harbor answers with the model you set up, which isn't on this Mac, so what it reads "
            + "to answer you goes to that model's provider. Change it in Settings \u{203A} Models."
    }

    /// How to use's line on Learn from my use: what it records, where, for how long,
    /// and where its switch is.
    nonisolated static let useLogLine = UseLogCopy.firstRunLine

    /// How to use's line on Full access: off by default (Ask before acting), opt-in for power
    /// users, what it auto-runs when turned on, and where its switch is (the row
    /// QuickSettingsText.fullAccess describes).
    nonisolated static let fullAccessLine = "Harbor asks before acting by default. Power users can opt in to Full access "
        + "in Settings \u{203A} Privacy \u{203A} What Harbor may do to auto-run routine commands and file changes "
        + "(it still asks before it sends mail or messages as you)."

    /// Beside the privacy policy link on the first screen.
    nonisolated static let ageLine = "Harbor is for people 18 and over."

    /// The Welcome step's three pictures: what stays on this Mac, what goes to the
    /// web and when, and the one download. The web line is the privacy promise the
    /// heading used to carry (only what a request needs goes to the site that
    /// answers it). A remote-only setup answers elsewhere, so it is told that. Pure.
    nonisolated static func welcomePromises(remoteOnly: Bool) -> [(icon: String, title: String, line: String)] {
        [
            remoteOnly
                ? ("cloud", "Answers from your model", "The model you set up isn't on this Mac, so what Harbor reads to answer goes to its provider.")
                : ("lock.fill", "Stays on your Mac", "Your mail, calendar and messages stay here. Harbor's AI runs on this Mac."),
            ("globe", "The web, only when you ask", "Only what a question needs, like search words or a town for the weather, "
                + "goes to a site such as DuckDuckGo, Wikipedia or Open-Meteo."),
            ("hand.raised.fill", "You stay in charge", "Harbor asks before it sends a message or an email for you."),
        ]
    }

    nonisolated static let voiceTitle = "Voice"

    /// The Voice card's line. Like the Keyboard card below it, it teaches ⌥⇧Space
    /// only when the key is Harbor's: when another app owns it, pressing it does
    /// nothing here, and the mic in Ask is the way to talk.
    nonisolated static func voiceLine(registered: Bool) -> String {
        // The voice key follows the Ask shortcut (Settings › General); ⌥ ⇧ Space by default.
        guard registered, let voice = AskShortcut.stored().voice else {
            return "Use the mic button in Ask to talk. Harbor can read its answers aloud too."
        }
        return "Press \(voice.display) and just talk. Harbor can read its answers aloud too."
    }

    /// A card's line on this Mac: its own, except Voice, which follows the key.
    nonisolated static func helpLine(title: String, line: String, voiceKeyRegistered: Bool) -> String {
        title == voiceTitle ? voiceLine(registered: voiceKeyRegistered) : line
    }

    /// Opt-in, off by default: macOS's answer is read, never assumed, and only
    /// the switch changes it.
    private var launchAtLoginRow: some View {
        let status = launchAtLogin.status
        return VStack(alignment: .leading, spacing: 0) {
            OnboardingCard(icon: "power", title: "Open Harbor when you log in",
                           detail: "So it's there at the top of your screen whenever you start your Mac.") {
                Toggle("Open Harbor when you log in", isOn: Binding(
                    get: { LaunchAtLogin.isOn(status) },
                    set: { launchAtLogin.set($0) }))
                    .toggleStyle(.switch).labelsHidden().controlSize(.small)
                    .disabled(qaFixture)
            }
            if let note = launchAtLogin.problem ?? LaunchAtLogin.note(status) {
                HStack(alignment: .top, spacing: 10) {
                    Text(note).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 8)
                    Button("Open Login Items") { SMAppService.openSystemSettingsLoginItems() }
                        .buttonStyle(FirstRunButtonStyle())
                }
                .padding(.bottom, 9)
            }
        }
    }

    /// One line per notch tab, in the notch's order: Ask, Brief, Day and the
    /// wildcard tabs the person chose on the You step.
    static var tabLines: [(tab: String, line: String)] { tabLines(for: NotchTab.strip) }

    static func tabCountWord(_ count: Int) -> String {
        ["three", "four", "five"].indices.contains(count - 3) ? ["three", "four", "five"][count - 3] : String(count)
    }

    static func tabLines(for strip: [NotchTab]) -> [(tab: String, line: String)] {
        strip.map { ($0.title, WildcardTabs.tourLine($0)) }
    }

    /// Where Harbor is on this display, in words that match the picture.
    static func findLine(_ style: SurfaceLayout.Style) -> String {
        switch style {
        case .notch:
            return "Hover or click the notch at the top centre of your screen. Harbor's icon is in the menu bar too: "
                + "click it to open Harbor, right-click it for Settings."
        case .menuBar:
            return "Push the pointer against the top centre of your screen, or click Harbor's icon in the menu bar. "
                + "Right-click the icon for Settings."
        case .floating:
            return "Hover the small bar at the top centre of your screen, or click Harbor's icon in the menu bar. "
                + "Right-click the icon for Settings."
        }
    }

    /// The shortcuts this Mac really has. A combination another app owns does
    /// nothing in Harbor, so it is not taught; the top of the screen always works.
    /// `keys` is the Ask shortcut as Settings › General has it (⌥ Space by default).
    static func shortcutsLine(ask: Bool, voice: Bool, keys: AskShortcut = .stored()) -> String {
        let askKey = keys.display
        let voiceKey = keys.voice?.display
        switch (ask, voice && voiceKey != nil) {
        case (true, true): return "\(askKey) to ask  ·  \(voiceKey ?? "") to ask by voice"
        case (true, false): return "\(askKey) to ask"
        case (false, true): return "Another app uses \(askKey), so open Harbor from the top of the screen  ·  \(voiceKey ?? "") to ask by voice"
        case (false, false): return "Another app uses Harbor's shortcuts, so open it from the top of the screen or the menu bar"
        }
    }

    /// The live check under the shortcuts: an invitation, then the proof once
    /// ⌥Space has really opened Ask. Nothing when another app owns the key.
    static func shortcutTry(registered: Bool, pressed: Bool, keys: AskShortcut = .stored()) -> String? {
        guard registered else { return nil }
        return pressed ? "That's it — \(keys.display) works." : "Try it now: press \(keys.display)."
    }

    /// How to open Harbor on this display, in words that match what's drawn there.
    static func openHint(_ style: SurfaceLayout.Style) -> String {
        switch style {
        case .notch: return "Harbor lives here — hover or click"
        case .menuBar: return "Harbor lives here — push the pointer to the top"
        case .floating: return "Harbor lives here — hover or click"
        }
    }
}

struct FirstRunButtonStyle: ButtonStyle {
    var primary = false
    var tinted = false
    @Environment(\.isEnabled) private var enabled

    func makeBody(configuration: Configuration) -> some View {
        // Big enough to find and hit at a glance: mint with dark text for the way on,
        // soft mint tint for recommended in-card actions, a quiet outline for everything else.
        let fill: Color = primary ? OnboardingPalette.mint
            : tinted ? OnboardingPalette.tileFill
            : Color.white.opacity(0.07)
        let foreground: Color = primary ? OnboardingPalette.onMint
            : tinted ? OnboardingPalette.mintLight
            : Theme.textPrimary
        let stroke: Color = primary ? .clear
            : tinted ? OnboardingPalette.mint.opacity(0.42)
            : Theme.chipStroke
        configuration.label
            .font(.system(size: 14, weight: .semibold))
            .foregroundStyle(foreground)
            .padding(.horizontal, 16).padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 10).fill(fill))
            .contentShape(RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(stroke))
            .opacity(enabled ? (configuration.isPressed ? 0.8 : 1) : 0.4)
    }
}

/// What the remembered Automation answers need from UserDefaults, so their checks
/// can run on an in-memory store instead of writing a preferences file.
protocol AutomationAnswerStore: AnyObject {
    func string(forKey defaultName: String) -> String?
    func set(_ value: Any?, forKey defaultName: String)
    func removeObject(forKey defaultName: String)
}

extension UserDefaults: AutomationAnswerStore {}

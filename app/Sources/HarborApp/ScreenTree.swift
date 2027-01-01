import AppKit
import ApplicationServices
import Foundation

// App control's reading of the front window (docs/plans/2026-12-18-app-control.md).
// Everything here runs on ScreenBridge's serial queue, never on the main thread:
// every Accessibility call is a round trip to the other app, and each one is
// bounded by a 0.25 s messaging timeout, as PageReader does.

/// An Accessibility element as a dictionary key: equal when CFEqual says so.
struct ScreenElementKey: Hashable, @unchecked Sendable {
    let element: AXUIElement
    static func == (a: ScreenElementKey, b: ScreenElementKey) -> Bool { CFEqual(a.element, b.element) }
    func hash(into hasher: inout Hasher) { hasher.combine(CFHash(element)) }
}

/// What a task remembers between events. Confined to ScreenBridge's queue.
final class ScreenTaskState {
    struct Record {
        var element: AXUIElement
        var role: String
        var label: String
        /// The role words of its emitted ancestors when it was last read.
        var ancestors: [String]
        var secure: Bool
        var pid: pid_t
        /// The fingerprint the snapshot sent for it.
        var fp: String
    }

    let taskID: String
    var ids = ScreenLogic.IDRegistry<ScreenElementKey>()
    var records: [Int: Record] = [:]
    /// Where Return and Space went in the last snapshot this task sent: the
    /// front pid, the focused element and the default button it reported. Nil
    /// before the first snapshot and after one that was refused or failed.
    var keyTarget: ScreenLogic.KeyTarget<ScreenElementKey>?
    /// The app the last snapshot sent was read from, and the other processes
    /// its walk accepted (checked against the never list). Every action is
    /// bound to these; nil and empty under the same rule as `keyTarget`.
    var snapshotPID: pid_t?
    var acceptedPIDs: Set<pid_t> = []
    /// The app this task last read a window from, kept for the whole task (unlike
    /// `snapshotPID`): with Harbor in front, an earlier app other than this one
    /// means the person went elsewhere, and it is never brought forward.
    var lastReadPID: pid_t?
    /// When Harbor last answered an event of this task (systemUptime): input
    /// after it, not aimed at Harbor, is the person taking over.
    var lastAnswerAt: Double?
    var lastEvent = Date()
    /// Actions performed so far: the first is never refused for the person's input.
    var actions = 0
    /// The apps whose AXManualAccessibility this task switched on, to switch off at the end.
    var manualAccessibilityPIDs: Set<pid_t> = []
    /// Apps already prepared (Chromium/Electron) in this task.
    var prepared: Set<pid_t> = []

    init(taskID: String) { self.taskID = taskID }
}

/// The last ordinary app that was in front other than Harbor: the app a request
/// made in Harbor's panel or window acts on (ScreenLogic.targetChoice). Followed
/// from launch through NSWorkspace's activation notifications, so it serves the
/// notch panel, the Harbor window and anything else that brings Harbor forward
/// alike; OverlayPanel's own `appBeforeOpen` is the panel's alone and is gone
/// once the panel closes. Only the app is kept, never anything about its windows.
enum ScreenFrontTracker {
    private static let lock = NSLock()
    private static var last: NSRunningApplication?
    private static var observer: NSObjectProtocol?

    /// Starts following the front app. Call on the main thread, as early as
    /// launch: the person asks after Harbor came forward, so what was in front
    /// before must already be known. Calling it again does nothing.
    static func install() {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { install() }
            return
        }
        guard observer == nil else { return }
        note(NSWorkspace.shared.frontmostApplication)
        observer = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: nil) { notification in
            note(notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)
        }
    }

    private static func note(_ app: NSRunningApplication?) {
        guard let app,
              ScreenLogic.remembersAsTarget(isHarbor: app.processIdentifier == ProcessInfo.processInfo.processIdentifier,
                                            isRegular: app.activationPolicy == .regular) else { return }
        lock.lock()
        last = app
        lock.unlock()
    }

    /// The last ordinary app in front other than Harbor, or nil when none was
    /// seen since launch.
    static func remembered() -> NSRunningApplication? {
        lock.lock()
        defer { lock.unlock() }
        return last
    }
}

/// Small Accessibility helpers shared by the reader and the actor.
enum ScreenAX {
    /// The value as an element, with the messaging timeout set on it: every
    /// element app control calls into comes through here or is an application
    /// element with the timeout set where it is made, so no call waits on a
    /// stuck app for longer than the timeout.
    static func element(_ value: CFTypeRef?) -> AXUIElement? {
        guard let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        let el = value as! AXUIElement
        AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
        return el
    }

    static func copy(_ el: AXUIElement, _ name: String) -> (AXError, CFTypeRef?) {
        var value: CFTypeRef?
        let error = AXUIElementCopyAttributeValue(el, name as CFString, &value)
        return (error, value)
    }

    static func attr(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
        let (error, value) = copy(el, name)
        return error == .success ? value : nil
    }

    static func string(_ el: AXUIElement, _ name: String) -> String? {
        text(attr(el, name))
    }

    static func text(_ value: Any?) -> String? {
        if let s = value as? String { return s }
        if let a = value as? NSAttributedString { return a.string }
        return nil
    }

    static func children(_ el: AXUIElement, _ name: String = kAXChildrenAttribute as String) -> [AXUIElement] {
        guard let value = attr(el, name), CFGetTypeID(value) == CFArrayGetTypeID() else { return [] }
        return (value as? [AnyObject] ?? []).compactMap { element($0 as CFTypeRef) }
    }

    static func point(_ value: Any?) -> CGPoint? {
        guard let value, CFGetTypeID(value as CFTypeRef) == AXValueGetTypeID() else { return nil }
        var out = CGPoint.zero
        return AXValueGetValue(value as! AXValue, .cgPoint, &out) ? out : nil
    }

    static func size(_ value: Any?) -> CGSize? {
        guard let value, CFGetTypeID(value as CFTypeRef) == AXValueGetTypeID() else { return nil }
        var out = CGSize.zero
        return AXValueGetValue(value as! AXValue, .cgSize, &out) ? out : nil
    }

    static func frame(_ el: AXUIElement) -> CGRect? {
        let values = batch(el, [kAXPositionAttribute as String, kAXSizeAttribute as String])
        guard let origin = point(values.first ?? nil), let extent = size(values.last ?? nil) else { return nil }
        return CGRect(origin: origin, size: extent)
    }

    static func bool(_ value: Any?) -> Bool? {
        if let n = value as? NSNumber { return n.boolValue }
        if let b = value as? Bool { return b }
        return nil
    }

    static func actions(_ el: AXUIElement) -> [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(el, &names) == .success, let names else { return [] }
        return names as? [String] ?? []
    }

    static func settable(_ el: AXUIElement, _ name: String) -> Bool {
        var settable = DarwinBoolean(false)
        return AXUIElementIsAttributeSettable(el, name as CFString, &settable) == .success && settable.boolValue
    }

    /// Several attributes in one round trip. Missing ones come back nil. `status`
    /// is the call's own result (a timeout is `.cannotComplete`).
    static func batch(_ el: AXUIElement, _ names: [String], status: UnsafeMutablePointer<AXError>? = nil) -> [CFTypeRef?] {
        var values: CFArray?
        let error = AXUIElementCopyMultipleAttributeValues(el, names as CFArray, AXCopyMultipleAttributeOptions(rawValue: 0), &values)
        status?.pointee = error
        guard error == .success, let values, CFArrayGetCount(values) == names.count else {
            return Array(repeating: nil, count: names.count)
        }
        let array = values as NSArray as [AnyObject]
        return array.map { raw -> CFTypeRef? in
            if raw is NSNull { return nil }
            if CFGetTypeID(raw) == AXValueGetTypeID(), AXValueGetType(raw as! AXValue) == .axError { return nil }
            return raw
        }
    }

    /// The element is still alive in its app.
    static func isValid(_ el: AXUIElement) -> Bool {
        AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
        let (error, _) = copy(el, kAXRoleAttribute as String)
        return error != .invalidUIElement
    }

    static func pid(_ el: AXUIElement) -> pid_t? {
        var pid: pid_t = 0
        return AXUIElementGetPid(el, &pid) == .success ? pid : nil
    }

    /// The window an element belongs to, when it says.
    static func window(of el: AXUIElement) -> AXUIElement? {
        element(attr(el, kAXWindowAttribute as String))
    }

    /// The app's focused window, else its main window, else its first window.
    static func frontWindow(of app: AXUIElement) -> AXUIElement? {
        if let w = element(attr(app, kAXFocusedWindowAttribute as String)) { return w }
        if let w = element(attr(app, kAXMainWindowAttribute as String)) { return w }
        return children(app, kAXWindowsAttribute as String).first
    }

    /// What Return and Escape press in a window: its default and cancel
    /// buttons, overridden by those of an attached sheet (a sheet makes the
    /// window modal). Read fresh from the window each time.
    static func windowButtons(_ window: AXUIElement) -> (defaultButton: AXUIElement?, cancelButton: AXUIElement?, sheet: Bool) {
        AXUIElementSetMessagingTimeout(window, ScreenLogic.messagingTimeout)
        let w = batch(window, [kAXDefaultButtonAttribute as String, kAXCancelButtonAttribute as String])
        var defaultButton = element(w[0]), cancelButton = element(w[1])
        var sheet = false
        for child in children(window) {
            AXUIElementSetMessagingTimeout(child, ScreenLogic.messagingTimeout)
            guard string(child, kAXRoleAttribute as String) == "AXSheet" else { continue }
            sheet = true
            let s = batch(child, [kAXDefaultButtonAttribute as String, kAXCancelButtonAttribute as String])
            if let d = element(s[0]) { defaultButton = d }
            if let c = element(s[1]) { cancelButton = c }
        }
        return (defaultButton, cancelButton, sheet)
    }

    /// The app's focused element, when it belongs to that app.
    static func focusedElement(of app: AXUIElement, pid: pid_t) -> AXUIElement? {
        guard let focused = element(attr(app, kAXFocusedUIElementAttribute as String)),
              ScreenAX.pid(focused) == pid else { return nil }
        AXUIElementSetMessagingTimeout(focused, ScreenLogic.messagingTimeout)
        return focused
    }
}

enum ScreenTree {
    /// Attributes read in one round trip per element. The value is never among
    /// them: it is read separately, and only when the element is not secure.
    private static let batchNames: [String] = [
        kAXRoleAttribute as String, kAXSubroleAttribute as String, kAXTitleAttribute as String,
        kAXDescriptionAttribute as String, kAXHelpAttribute as String, "AXPlaceholderValue",
        kAXEnabledAttribute as String, kAXFocusedAttribute as String, kAXSelectedAttribute as String,
        kAXPositionAttribute as String, kAXSizeAttribute as String, kAXChildrenAttribute as String,
        kAXTitleUIElementAttribute as String, kAXURLAttribute as String, kAXVisibleRowsAttribute as String,
    ]
    private enum B: Int {
        case role, subrole, title, description, help, placeholder, enabled, focused, selected
        case position, size, children, titleElement, url, visibleRows
    }

    /// The front app as app control sees it, or the error to answer with.
    struct Front {
        var app: NSRunningApplication
        var pid: pid_t
        var name: String
        var bundleID: String
    }

    static var harborBundleID: String { Bundle.main.bundleIdentifier ?? "" }

    /// The app app control uses, or the error to answer with. That is the app in
    /// front, unless it is Harbor: asking in Harbor's panel or window makes Harbor
    /// the frontmost app, so then it is the app the person was using just before
    /// (ScreenFrontTracker), given the front again here so the person sees where
    /// Harbor works and keys land in it. Harbor never reads its own windows.
    /// `bound` is the app this task last read: when the person has since gone to
    /// another app, that app is reported where it is (`forAction` false, so the
    /// task stops as for any app that came to the front) or refused as stale
    /// (`forAction` true), and never brought forward. The never list applies to
    /// the app actually used, before it is brought forward. The app that has
    /// keyboard focus system-wide is checked too: a sign-in or permission dialog
    /// can hold the keyboard without being the front app. Harbor never gives
    /// the front away while the person is typing in it (ScreenLogic.typingInHarbor),
    /// and a key pressed while it was handing the front over stops the task.
    static func front(state: ScreenTaskState, forAction: Bool) -> Result<Front, ScreenFailure> {
        let bound = state.lastReadPID
        let harbor = ProcessInfo.processInfo.processIdentifier
        let frontApp = NSWorkspace.shared.frontmostApplication
        let remembered = ScreenFrontTracker.remembered()
        let choice = ScreenLogic.targetChoice(
            frontPID: frontApp?.processIdentifier, harborPID: harbor,
            remembered: remembered.map {
                ScreenLogic.RememberedApp(pid: $0.processIdentifier, name: $0.localizedName ?? "",
                                          running: !$0.isTerminated, hidden: $0.isHidden)
            },
            snapshotPID: bound)
        let app: NSRunningApplication
        switch choice {
        case .refuse(let detail):
            return .failure(ScreenFailure(ScreenLogic.errNoWindow, detail))
        case .front:
            guard let frontApp else { return .failure(ScreenFailure(ScreenLogic.errNoWindow, "No app is in front.")) }
            app = frontApp
        case .moved:
            guard !forAction, let other = remembered else {
                return .failure(ScreenFailure(ScreenLogic.errStale, "A different app came to the front."))
            }
            if let blocked = floorCheck(pid: other.processIdentifier) { return .failure(blocked) }
            app = other
        case .bringBack:
            guard let other = remembered else {
                return .failure(ScreenFailure(ScreenLogic.errNoWindow, ScreenLogic.noEarlierApp))
            }
            // Never brought forward when Harbor may not use it.
            if let blocked = floorCheck(pid: other.processIdentifier) { return .failure(blocked) }
            // Not while the person is typing in Harbor: their next keys would
            // go into that app. Nothing is activated.
            if ScreenLogic.typingInHarbor(secondsSince: hardwareSecondsSince(),
                                          now: ProcessInfo.processInfo.systemUptime, harborFrontmost: true,
                                          harborTextHasKeyboard: harborTextHasKeyboard(),
                                          lastPostedAt: ScreenActor.lastPostedAt, lastAnswerAt: state.lastAnswerAt) {
                return .failure(ScreenFailure(ScreenLogic.errUserActive, ScreenLogic.typingInHarborDetail))
            }
            let handingOver = ProcessInfo.processInfo.systemUptime
            if let failure = bringForward(other) { return .failure(failure) }
            // A key pressed since the hand-over began went to Harbor or already
            // to that app: either way the person is at the keyboard, so nothing
            // is read or done.
            if ScreenLogic.inputSince(secondsSince: [.key: hardwareSecondsSince()[.key] ?? .infinity],
                                      now: ProcessInfo.processInfo.systemUptime, start: handingOver) {
                return .failure(ScreenFailure(ScreenLogic.errUserActive, ScreenLogic.keyDuringSwitchDetail))
            }
            app = other
        }
        let pid = app.processIdentifier
        let front = Front(app: app, pid: pid, name: app.localizedName ?? "", bundleID: app.bundleIdentifier ?? "")
        if let blocked = floorCheck(pid: pid) { return .failure(blocked) }
        let systemWide = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(systemWide, ScreenLogic.messagingTimeout)
        if let focusedApp = ScreenAX.element(ScreenAX.attr(systemWide, kAXFocusedApplicationAttribute as String)),
           let focusedPID = ScreenAX.pid(focusedApp), focusedPID != pid,
           focusedPID != harbor,
           let blocked = floorCheck(pid: focusedPID) {
            return .failure(blocked)
        }
        return .success(front)
    }

    /// Seconds since the person's last key press, click and scroll, read from
    /// the HID system state (hardware input; pointer movement is not one).
    static func hardwareSecondsSince() -> [ScreenLogic.InputKind: Double] {
        func since(_ type: CGEventType) -> Double {
            CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: type)
        }
        return [
            .key: since(.keyDown),
            .click: min(since(.leftMouseDown), since(.rightMouseDown), since(.otherMouseDown)),
            .scroll: since(.scrollWheel),
        ]
    }

    /// Whether a text input in one of Harbor's windows has the keyboard: the
    /// key window's first responder is an editable text view (a text field's
    /// field editor, a text editor) or an editable text field. A focused card
    /// button is not one.
    static func harborTextHasKeyboard() -> Bool {
        DispatchQueue.main.sync { () -> Bool in
            guard let window = NSApp.keyWindow, window.isVisible,
                  let responder = window.firstResponder else { return false }
            if let view = responder as? NSTextView { return view.isEditable }
            if let field = responder as? NSTextField { return field.isEditable }
            return false
        }
    }

    /// Gives `app` the front again (Harbor is the frontmost app, so it may hand
    /// activation over, as OverlayPanel.returnKeyboard does) and waits for it to
    /// be in front and for its window to take the keyboard. Nil once it is.
    private static func bringForward(_ app: NSRunningApplication) -> ScreenFailure? {
        DispatchQueue.main.sync {
            if #available(macOS 14.0, *) {
                NSApp.yieldActivation(to: app)
                if !app.activate(from: NSRunningApplication.current, options: []) { _ = app.activate(options: []) }
            } else {
                _ = app.activate(options: [])
            }
        }
        let started = ProcessInfo.processInfo.systemUptime
        while ProcessInfo.processInfo.systemUptime - started < ScreenLogic.bringBackWait {
            if NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier {
                Thread.sleep(forTimeInterval: ScreenLogic.bringBackSettle)
                return nil
            }
            Thread.sleep(forTimeInterval: 0.05)
        }
        let name = app.localizedName ?? ""
        return ScreenFailure(ScreenLogic.errNoWindow,
                             "\(name.isEmpty ? "The app you were using" : name) didn't come to the front.")
    }

    /// The never list for the process `pid`, by its resolved bundle id and name.
    /// A process that can't be resolved to an app is refused.
    static func floorCheck(pid: pid_t) -> ScreenFailure? {
        if pid == ProcessInfo.processInfo.processIdentifier {
            return ScreenFailure(ScreenLogic.errBlocked, "Harbor doesn't use its own windows.")
        }
        guard let app = NSRunningApplication(processIdentifier: pid) else {
            return ScreenFailure(ScreenLogic.errBlocked, "Harbor couldn't tell which app that is.")
        }
        var names = [app.localizedName ?? ""]
        if let url = app.bundleURL { names.append(url.deletingPathExtension().lastPathComponent) }
        if let reason = ScreenLogic.floorReason(bundleID: app.bundleIdentifier ?? "", appNames: names,
                                                harborBundleID: harborBundleID) {
            return ScreenFailure(ScreenLogic.errBlocked, reason)
        }
        return nil
    }

    // MARK: Chromium and Electron

    /// At a task's first event for an app: a Chromium browser or Electron app
    /// shows its tree only after AXManualAccessibility is set. Set it (unless
    /// VoiceOver is on, which already does), remember that this task did, and
    /// give the tree a moment to appear.
    static func prepare(_ front: Front, state: ScreenTaskState) {
        guard !state.prepared.contains(front.pid) else { return }
        state.prepared.insert(front.pid)
        guard !NSWorkspace.shared.isVoiceOverEnabled else { return }
        let frameworks = (try? FileManager.default.contentsOfDirectory(
            atPath: (front.app.bundleURL?.path ?? "") + "/Contents/Frameworks")) ?? []
        guard ScreenLogic.needsManualAccessibility(bundleID: front.bundleID, frameworks: frameworks) else { return }
        let axApp = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        let name = "AXManualAccessibility" as CFString
        var before: CFTypeRef?
        let read = AXUIElementCopyAttributeValue(axApp, name, &before)
        if read == .success, ScreenAX.bool(before) == true { return }
        guard AXUIElementSetAttributeValue(axApp, name, kCFBooleanTrue) == .success else { return }
        state.manualAccessibilityPIDs.insert(front.pid)
        switchedOnLock.lock()
        switchedOn.insert(front.pid)
        switchedOnLock.unlock()
        Thread.sleep(forTimeInterval: 0.3)
    }

    /// Switches AXManualAccessibility back off for the apps this task switched it on for.
    static func restore(_ state: ScreenTaskState) {
        let pids = state.manualAccessibilityPIDs
        state.manualAccessibilityPIDs = []
        switchOff(pids)
    }

    /// Every app AXManualAccessibility is on for because of app control, across
    /// tasks, so Harbor quitting mid-task can still switch it off. Guarded by
    /// `switchedOnLock`: written on the queue, read at termination on main.
    private static let switchedOnLock = NSLock()
    private static var switchedOn: Set<pid_t> = []

    /// At Harbor's termination: switches AXManualAccessibility off everywhere
    /// app control switched it on. Bounded by the messaging timeout per app.
    static func restoreAllForTermination() {
        switchedOnLock.lock()
        let pids = switchedOn
        switchedOnLock.unlock()
        switchOff(pids)
    }

    private static func switchOff(_ pids: Set<pid_t>) {
        for pid in pids where NSRunningApplication(processIdentifier: pid) != nil {
            let axApp = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
            AXUIElementSetAttributeValue(axApp, "AXManualAccessibility" as CFString, kCFBooleanFalse)
        }
        switchedOnLock.lock()
        switchedOn.subtract(pids)
        switchedOnLock.unlock()
    }

    /// The process holding the keyboard system-wide, unless it is Harbor or
    /// can't be read (then nil).
    static func keyboardPID() -> pid_t? {
        let systemWide = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(systemWide, ScreenLogic.messagingTimeout)
        guard let app = ScreenAX.element(ScreenAX.attr(systemWide, kAXFocusedApplicationAttribute as String)),
              let pid = ScreenAX.pid(app), pid != ProcessInfo.processInfo.processIdentifier else { return nil }
        return pid
    }

    // MARK: Reading

    /// Reads the front window into the snapshot wire dictionary (contract.py
    /// Snapshot.from_wire), or an error dictionary.
    static func snapshot(state: ScreenTaskState, maxNodes: Int?) -> [String: Any] {
        let started = DispatchTime.now().uptimeNanoseconds
        // Set again only when this snapshot is sent with a window in it.
        state.keyTarget = nil
        state.snapshotPID = nil
        state.acceptedPIDs = []
        let front: Front
        switch self.front(state: state, forAction: false) {
        case .failure(let failure): return failure.wire
        case .success(let found): front = found
        }
        guard Permissions.hasAccessibilityAccess(for: front.pid) else {
            return ScreenLogic.failure(ScreenLogic.errNotPermitted,
                                       "Harbor needs \(PrivacyNames.accessibility) to use other apps.")
        }
        prepare(front, state: state)
        let axApp = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        // Read fresh from the application element every time (never a cached
        // window), so a sheet or dialog that appeared while settling is here.
        guard let window = ScreenAX.frontWindow(of: axApp) else {
            return ScreenLogic.failure(ScreenLogic.errNoWindow, "\(front.name.isEmpty ? "The app in front" : front.name) has no window open.")
        }
        AXUIElementSetMessagingTimeout(window, ScreenLogic.messagingTimeout)
        if let pid = ScreenAX.pid(window), pid != front.pid, let blocked = floorCheck(pid: pid) { return blocked.wire }

        var walk = Walk(state: state, pid: front.pid, cap: ScreenLogic.clampNodes(maxNodes),
                        deadline: started + UInt64(ScreenLogic.walkBudget * 1_000_000_000))
        if let pid = ScreenAX.pid(window), pid != front.pid { walk.accepted.insert(pid) }

        // The window itself: title, modality, its default and cancel buttons.
        let windowNames = [kAXTitleAttribute as String, kAXSubroleAttribute as String, kAXModalAttribute as String,
                           kAXPositionAttribute as String, kAXSizeAttribute as String, kAXChildrenAttribute as String]
        let w = ScreenAX.batch(window, windowNames)
        let title = ScreenLogic.clean(ScreenAX.text(w[0]) ?? "", limit: ScreenLogic.labelLimit)
        let subrole = ScreenAX.text(w[1]) ?? ""
        var clip = CGRect.null
        if let origin = ScreenAX.point(w[3]), let extent = ScreenAX.size(w[4]) {
            clip = CGRect(origin: origin, size: extent)
        }
        let children = (w[5] as? [AnyObject] ?? []).compactMap { ScreenAX.element($0 as CFTypeRef) }
        // An attached sheet is part of the window and makes it modal; its own
        // default and cancel buttons are the ones Return and Escape press.
        let buttons = ScreenAX.windowButtons(window)
        let modal = ScreenAX.bool(w[2]) == true || subrole == "AXDialog" || subrole == "AXSystemDialog" || buttons.sheet
        // A sheet first: it is what the person is looking at. Roles are read
        // once, never from inside the sort's comparator.
        let roles = children.map { ScreenAX.string($0, kAXRoleAttribute as String) ?? "" }
        let ordered = zip(children, roles).enumerated().sorted { a, b in
            let rankA = a.element.1 == "AXSheet" ? 0 : 1, rankB = b.element.1 == "AXSheet" ? 0 : 1
            return rankA != rankB ? rankA < rankB : a.offset < b.offset
        }.map { $0.element.0 }
        if clip.isNull { clip = .zero }
        for child in ordered {
            guard walk.goOn else { break }
            walk.visit(child, parent: nil, depth: 0, clip: clip, inScroll: false, ancestors: [])
        }
        // An open contextual or pop-up menu hangs off the app, not the window.
        if walk.goOn {
            for child in ScreenAX.children(axApp) where ScreenAX.string(child, kAXRoleAttribute as String) == "AXMenu" {
                walk.visit(child, parent: nil, depth: 0, clip: .zero, inScroll: false, ancestors: [])
            }
        }

        // The default and cancel buttons and the focused element are always
        // there, even past the cap.
        let focused = ScreenAX.focusedElement(of: axApp, pid: front.pid)
        var defaultID: Int?, cancelID: Int?, focusID: Int?
        if let button = buttons.defaultButton { defaultID = walk.ensure(button) }
        if let button = buttons.cancelButton { cancelID = walk.ensure(button) }
        if let element = focused { focusID = walk.ensure(element) }

        // The never list once more, now that the walk is done: if an app on it
        // came to the front meanwhile, the answer is that refusal.
        // Harbor itself coming to the front (a card clicked in its panel) is not that.
        if let now = NSWorkspace.shared.frontmostApplication?.processIdentifier,
           ScreenLogic.frontChangeMatters(nowPID: now, readPID: front.pid,
                                          harborPID: ProcessInfo.processInfo.processIdentifier),
           let blocked = floorCheck(pid: now) {
            return blocked.wire
        }

        // The app every following action is bound to, and the other processes
        // this walk accepted.
        state.snapshotPID = front.pid
        state.lastReadPID = front.pid
        state.acceptedPIDs = walk.accepted
        // What Return and Space would act on, as this snapshot reports it.
        state.keyTarget = ScreenLogic.KeyTarget(
            pid: front.pid,
            focus: focusID == nil ? nil : focused.map { ScreenElementKey(element: $0) },
            defaultButton: defaultID == nil ? nil : buttons.defaultButton.map { ScreenElementKey(element: $0) })

        let elapsed = Int((DispatchTime.now().uptimeNanoseconds - started) / 1_000_000)
        return ScreenLogic.snapshotWire(appName: front.name, bundleID: front.bundleID, title: title, modal: modal,
                                        defaultID: defaultID, cancelID: cancelID, focusID: focusID,
                                        nodes: walk.nodes, truncated: walk.truncated, elapsedMS: elapsed)
    }

    /// One walk of a window: depth first, in reading order, parents before children.
    private struct Walk {
        let state: ScreenTaskState
        let pid: pid_t
        let cap: Int
        let deadline: UInt64
        var nodes: [ScreenLogic.Node] = []
        /// Element → index in `nodes`, for this snapshot.
        var emitted: [ScreenElementKey: Int] = [:]
        var visited = 0
        var timeouts = 0
        var truncated = false
        /// Elements entered in this walk: an app that reports a cycle is not
        /// walked twice round it.
        var seen: Set<ScreenElementKey> = []
        /// Other processes met in this walk, and whether the never list let them through.
        var verdicts: [pid_t: Bool] = [:]
        var accepted: Set<pid_t> = []

        init(state: ScreenTaskState, pid: pid_t, cap: Int, deadline: UInt64) {
            self.state = state
            self.pid = pid
            self.cap = cap
            self.deadline = deadline
        }

        var goOn: Bool {
            !truncated
        }

        /// Whether an element's process may be read: the window's app, or
        /// another process the never list lets through (checked once per walk).
        /// An element whose process can't be told is skipped.
        mutating func allows(_ el: AXUIElement) -> Bool {
            guard let owner = ScreenAX.pid(el) else { return false }
            if owner == pid { return true }
            if let verdict = verdicts[owner] { return verdict }
            let ok = ScreenTree.floorCheck(pid: owner) == nil
            verdicts[owner] = ok
            if ok { accepted.insert(owner) }
            return ok
        }

        private mutating func checkLimits() -> Bool {
            if nodes.count >= cap || visited >= cap * ScreenLogic.visitFactor || timeouts >= ScreenLogic.maxTimeouts
                || DispatchTime.now().uptimeNanoseconds >= deadline {
                truncated = true
                return false
            }
            return true
        }

        /// What one element says about itself.
        private struct Read {
            var roleAX = ""
            var role = "element"
            var secure = false
            var label = ""
            var value = ""
            var rawValue: CFTypeRef?
            var placeholder = ""
            var enabled = true
            var focused = false
            var selected = false
            var frame: CGRect?
            var children: [AXUIElement] = []
            var visibleRows: [AXUIElement]?
            var url = ""
            /// The value was asked for and couldn't be read.
            var valueUnread = false
        }

        /// Reads one element; nil when it is skipped or could not be read.
        private mutating func read(_ el: AXUIElement) -> Read? {
            AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
            var status = AXError.success
            let v = ScreenAX.batch(el, ScreenTree.batchNames, status: &status)
            if status == .cannotComplete { timeouts += 1; return nil }
            if status != .success { return nil }
            var r = Read()
            r.roleAX = ScreenAX.text(v[B.role.rawValue]) ?? ""
            let subrole = ScreenAX.text(v[B.subrole.rawValue]) ?? ""
            guard let word = ScreenLogic.roleWord(role: r.roleAX, subrole: subrole) else { return nil }
            r.role = word
            r.secure = ScreenLogic.isSecure(role: r.roleAX, subrole: subrole)
            r.enabled = ScreenAX.bool(v[B.enabled.rawValue]) ?? true
            r.focused = ScreenAX.bool(v[B.focused.rawValue]) ?? false
            r.selected = ScreenAX.bool(v[B.selected.rawValue]) ?? false
            if let origin = ScreenAX.point(v[B.position.rawValue]), let extent = ScreenAX.size(v[B.size.rawValue]) {
                r.frame = CGRect(origin: origin, size: extent)
            }
            r.children = (v[B.children.rawValue] as? [AnyObject] ?? []).compactMap { ScreenAX.element($0 as CFTypeRef) }
            if let rows = v[B.visibleRows.rawValue] as? [AnyObject] {
                r.visibleRows = rows.compactMap { ScreenAX.element($0 as CFTypeRef) }
            }
            if let url = v[B.url.rawValue] {
                if let u = url as? URL { r.url = ScreenLogic.clip(u.absoluteString, limit: ScreenLogic.urlLimit) }
                else if let s = url as? String { r.url = ScreenLogic.clip(s, limit: ScreenLogic.urlLimit) }
            }
            r.placeholder = ScreenLogic.clean(ScreenAX.text(v[B.placeholder.rawValue]) ?? "", limit: ScreenLogic.labelLimit)
            // The value: never for a secure field, not even read.
            if !r.secure, ScreenLogic.valueRoles.contains(word) {
                let (error, value) = ScreenAX.copy(el, kAXValueAttribute as String)
                if error == .cannotComplete { timeouts += 1 }
                r.rawValue = error == .success ? value : nil
                r.valueUnread = ScreenLogic.valueIsUnread(read: error == .success,
                                                          noValue: error == .noValue || error == .attributeUnsupported)
            }
            r.label = ScreenTree.elementLabel(word: word, title: v[B.title.rawValue],
                                              description: v[B.description.rawValue], help: v[B.help.rawValue],
                                              titleElement: v[B.titleElement.rawValue], value: r.rawValue)
            // Static text says what it says through its value, now its label.
            if word == "text" || word == "heading" { r.rawValue = nil }
            // A button with no label still says something through its value.
            if r.label.isEmpty, !r.secure, word == "button" || word == "menubutton", r.rawValue == nil {
                let (error, value) = ScreenAX.copy(el, kAXValueAttribute as String)
                if error == .cannotComplete { timeouts += 1 }
                if error == .success { r.rawValue = value }
            }
            if !ScreenLogic.toggleRoles.contains(word), word != "tab" {
                r.value = ScreenLogic.valueText(r.rawValue)
                if word == "cell", r.label.isEmpty { r.label = ScreenLogic.clip(r.value, limit: ScreenLogic.labelLimit); r.value = "" }
            }
            return r
        }

        /// Visits an element and its subtree. `parent` is the index in `nodes` of
        /// the nearest emitted ancestor. Returns false when it was off screen.
        @discardableResult
        mutating func visit(_ el: AXUIElement, parent: Int?, depth: Int, clip: CGRect, inScroll: Bool,
                            ancestors: [String], level: Int = 0) -> Bool {
            guard checkLimits() else { return true }
            let entering = ScreenElementKey(element: el)
            guard ScreenLogic.walkEnters(level: level, alreadyVisited: seen.contains(entering)) else { return true }
            seen.insert(entering)
            // Another process's element (a web view, a plug-in) only when the
            // never list lets that process through; otherwise its subtree is skipped.
            guard allows(el) else { return true }
            visited += 1
            guard let r = read(el) else { return true }
            let visibility = ScreenLogic.visibility(of: r.frame, in: clip)
            if visibility == .off { return false }

            let key = ScreenElementKey(element: el)
            var here = parent
            var childDepth = depth
            var childAncestors = ancestors
            // Text repeating its parent's label (a link's own text) says nothing new.
            let repeatsParent = r.role == "text" && parent.map { nodes[$0].label == r.label } == true
            let zeroSized = r.frame.map { $0.width <= 0 || $0.height <= 0 } ?? false
            if emitted[key] == nil, !repeatsParent, !zeroSized,
               ScreenLogic.emits(role: r.role, label: r.label, value: r.value) {
                here = emit(el, key: key, r, parent: parent, depth: depth, inScroll: inScroll, ancestors: ancestors)
                childDepth = depth + 1
                childAncestors = ancestors + [r.role]
            }

            var childClip = clip
            if r.role == "scrollarea", let frame = r.frame, frame.width > 0, frame.height > 0 {
                childClip = clip.width > 0 ? clip.intersection(frame) : frame
            }
            let scrolls = inScroll || r.role == "scrollarea"
            var children = r.children
            var hidden = 0
            if ScreenLogic.rowContainerRoles.contains(r.role) {
                if let rows = r.visibleRows, !rows.isEmpty {
                    let rowKeys = Set(rows.map { ScreenElementKey(element: $0) })
                    // Visible rows in place of all rows; the rest of the children (headers) stay.
                    let others = children.filter { !rowKeys.contains(ScreenElementKey(element: $0)) }
                    let allRows = children.count - others.count
                    hidden += max(0, allRows - rows.count)
                    children = rows + others
                }
            }
            var rowsSeen = 0
            for child in children {
                guard checkLimits() else { break }
                if ScreenLogic.rowContainerRoles.contains(r.role) {
                    AXUIElementSetMessagingTimeout(child, ScreenLogic.messagingTimeout)
                    if ScreenAX.string(child, kAXRoleAttribute as String) == "AXRow" {
                        rowsSeen += 1
                        if rowsSeen > ScreenLogic.rowCap { hidden += 1; continue }
                    }
                }
                if !visit(child, parent: here, depth: childDepth, clip: childClip, inScroll: scrolls,
                          ancestors: childAncestors, level: level + 1) {
                    hidden += 1
                }
            }
            if hidden > 0, let here { nodes[here].more += hidden }
            return true
        }

        /// Puts one element in the snapshot and in the task's records.
        private mutating func emit(_ el: AXUIElement, key: ScreenElementKey, _ r: Read, parent: Int?, depth: Int,
                                   inScroll: Bool, ancestors: [String]) -> Int {
            let id = state.ids.id(for: key)
            var node = ScreenLogic.Node(id: id, role: r.role)
            node.parent = parent.map { nodes[$0].id }
            node.depth = depth
            node.label = r.label
            node.value = r.secure ? "" : r.value
            node.placeholder = r.placeholder
            node.enabled = r.enabled
            node.focused = r.focused
            node.secure = r.secure
            node.url = r.role == "link" ? r.url : ""
            if ScreenLogic.toggleRoles.contains(r.role) { node.checked = ScreenLogic.checked(from: r.rawValue) }
            if r.role == "tab" { node.selected = r.selected || ScreenLogic.checked(from: r.rawValue) == "on" }
            if r.role == "row" || r.role == "cell" || r.role == "menuitem" { node.selected = r.selected }
            if ScreenLogic.pressableRoles.contains(r.role) {
                let actions = ScreenAX.actions(el)
                node.canPress = ScreenLogic.pressActions.contains(where: actions.contains)
            }
            if ScreenLogic.textLikeRoles.contains(r.role), !r.secure {
                node.canSet = ScreenAX.settable(el, kAXValueAttribute as String)
            }
            node.canScroll = inScroll || r.role == "scrollarea"
            node.fp = ScreenLogic.fingerprint(role: r.role, label: r.label, ancestors: ancestors)
            // Sent only for text that takes typing, where an empty value would mislead.
            node.valueUnread = r.valueUnread && !r.secure && ScreenLogic.textLikeRoles.contains(r.role)
            state.records[id] = ScreenTaskState.Record(element: el, role: r.role, label: r.label, ancestors: ancestors,
                                                       secure: r.secure, pid: ScreenAX.pid(el) ?? pid, fp: node.fp)
            nodes.append(node)
            emitted[key] = nodes.count - 1
            return nodes.count - 1
        }

        /// The id of an element that must be in the snapshot, adding it past the
        /// cap when the walk didn't reach it.
        mutating func ensure(_ el: AXUIElement) -> Int? {
            let key = ScreenElementKey(element: el)
            if let index = emitted[key] { return nodes[index].id }
            guard allows(el) else { return nil }
            guard let r = read(el) else { return nil }
            let index = emit(el, key: key, r, parent: nil, depth: 0, inScroll: false, ancestors: [])
            return nodes[index].id
        }
    }

    /// An element's label as the snapshot gives it, and as its fingerprint is
    /// recomputed: title, else description, else the text of the element that
    /// titles it, else help. Static text and headings speak through their value.
    static func elementLabel(word: String, title: CFTypeRef?, description: CFTypeRef?, help: CFTypeRef?,
                             titleElement: CFTypeRef?, value: CFTypeRef?) -> String {
        let titleText = ScreenAX.text(title) ?? "", descriptionText = ScreenAX.text(description) ?? ""
        var titleElementText: String?
        if titleText.isEmpty, descriptionText.isEmpty, let element = ScreenAX.element(titleElement) {
            AXUIElementSetMessagingTimeout(element, ScreenLogic.messagingTimeout)
            titleElementText = ScreenAX.string(element, kAXValueAttribute as String)
                ?? ScreenAX.string(element, kAXTitleAttribute as String)
        }
        if word == "text" || word == "heading" {
            let content = ScreenAX.text(value) ?? ""
            return ScreenLogic.chooseLabel(title: content.isEmpty ? titleText : content, description: descriptionText,
                                           titleElement: titleElementText, help: nil)
        }
        return ScreenLogic.chooseLabel(title: titleText, description: descriptionText,
                                       titleElement: titleElementText, help: ScreenAX.text(help))
    }

    // MARK: Resolving an id

    /// The element behind `id` in this task, checked: `not_found` for a number
    /// never handed out, `stale` for one whose element is gone or is no longer
    /// what was shown (its fingerprint, recomputed now, differs).
    static func resolve(_ id: Int, fp: String, state: ScreenTaskState) -> Result<ScreenTaskState.Record, ScreenFailure> {
        guard let record = state.records[id] else {
            return .failure(ScreenFailure(ScreenLogic.errNotFound, "There is no element \(id) in this window."))
        }
        let el = record.element
        guard ScreenAX.isValid(el) else {
            return .failure(ScreenFailure(ScreenLogic.errStale, "That element is no longer on screen."))
        }
        // The fingerprint recomputed now, the same way the snapshot computed it.
        let v = ScreenAX.batch(el, [kAXRoleAttribute as String, kAXSubroleAttribute as String,
                                    kAXTitleAttribute as String, kAXDescriptionAttribute as String,
                                    kAXHelpAttribute as String, kAXTitleUIElementAttribute as String])
        guard let word = ScreenLogic.roleWord(role: ScreenAX.text(v[0]) ?? "", subrole: ScreenAX.text(v[1]) ?? "") else {
            return .failure(ScreenFailure(ScreenLogic.errStale, "That element has changed."))
        }
        let secure = ScreenLogic.isSecure(role: ScreenAX.text(v[0]) ?? "", subrole: ScreenAX.text(v[1]) ?? "")
        var value: CFTypeRef?
        if !secure, ScreenLogic.valueRoles.contains(word) {
            value = ScreenAX.attr(el, kAXValueAttribute as String)
        }
        var label = elementLabel(word: word, title: v[2], description: v[3], help: v[4], titleElement: v[5], value: value)
        if word == "cell", label.isEmpty { label = ScreenLogic.clip(ScreenLogic.valueText(value), limit: ScreenLogic.labelLimit) }
        let live = ScreenLogic.fingerprint(role: word, label: label, ancestors: record.ancestors)
        guard ScreenLogic.fingerprintHolds(requested: fp, shown: record.fp, live: live) else {
            return .failure(ScreenFailure(ScreenLogic.errStale, fp.isEmpty
                ? "The request didn't say which element it meant; read the window again."
                : "That element has changed since it was read."))
        }
        if secure != record.secure {
            return .failure(ScreenFailure(ScreenLogic.errStale, "That element has changed since it was read."))
        }
        return .success(record)
    }
}

/// An error answer: one ERR_* code and one plain sentence.
struct ScreenFailure: Error {
    var code: String
    var detail: String
    init(_ code: String, _ detail: String) {
        self.code = code
        self.detail = detail
    }
    var wire: [String: Any] { ScreenLogic.failure(code, detail) }
}

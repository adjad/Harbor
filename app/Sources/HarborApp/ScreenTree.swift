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
    }

    let taskID: String
    var ids = ScreenLogic.IDRegistry<ScreenElementKey>()
    var records: [Int: Record] = [:]
    var lastEvent = Date()
    /// Actions performed so far: the first is never refused for the person's input.
    var actions = 0
    /// The app whose AXManualAccessibility this task switched on, to switch off at the end.
    var manualAccessibilityPID: pid_t?
    /// Apps already prepared (Chromium/Electron) in this task.
    var prepared: Set<pid_t> = []

    init(taskID: String) { self.taskID = taskID }
}

/// Small Accessibility helpers shared by the reader and the actor.
enum ScreenAX {
    static func element(_ value: CFTypeRef?) -> AXUIElement? {
        guard let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        return (value as! AXUIElement)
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

    /// The titles that decide whether a System Settings window is off limits:
    /// the window's, its sheets', and the selected sidebar rows' texts (bounded).
    static func settingsTitles(window: AXUIElement) -> [String] {
        AXUIElementSetMessagingTimeout(window, ScreenLogic.messagingTimeout)
        var titles: [String] = []
        if let title = string(window, kAXTitleAttribute as String) { titles.append(title) }
        var queue = children(window)
        var visited = 0
        while !queue.isEmpty, visited < 400 {
            let el = queue.removeFirst()
            visited += 1
            AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
            let role = string(el, kAXRoleAttribute as String) ?? ""
            if role == "AXSheet" || role == "AXWindow" {
                if let title = string(el, kAXTitleAttribute as String) { titles.append(title) }
            }
            if role == "AXOutline" || role == "AXTable" || role == "AXList" {
                for row in children(el, kAXSelectedRowsAttribute as String).prefix(3) {
                    titles.append(contentsOf: texts(in: row, limit: 12))
                }
                for item in children(el, kAXSelectedChildrenAttribute as String).prefix(3) {
                    titles.append(contentsOf: texts(in: item, limit: 12))
                }
                continue
            }
            if role == "AXScrollBar" || role == "AXWebArea" { continue }
            queue.append(contentsOf: children(el))
        }
        return titles
    }

    /// Texts of an element and its first descendants (titles, descriptions,
    /// static text values), at most `limit` elements.
    static func texts(in root: AXUIElement, limit: Int) -> [String] {
        var out: [String] = []
        var queue = [root]
        var visited = 0
        while !queue.isEmpty, visited < limit {
            let el = queue.removeFirst()
            visited += 1
            AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
            let values = batch(el, [kAXRoleAttribute as String, kAXTitleAttribute as String,
                                    kAXDescriptionAttribute as String])
            let role = text(values[0]) ?? ""
            for value in values.dropFirst() { if let s = text(value), !s.isEmpty { out.append(s) } }
            if role == "AXStaticText", let s = string(el, kAXValueAttribute as String), !s.isEmpty { out.append(s) }
            queue.append(contentsOf: children(el))
        }
        return out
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

    /// The app in front, unless it is Harbor (then nothing: Harbor never reads
    /// its own windows) or on the never list.
    static func front() -> Result<Front, ScreenFailure> {
        guard let app = NSWorkspace.shared.frontmostApplication else {
            return .failure(ScreenFailure(ScreenLogic.errNoWindow, "No app is in front."))
        }
        let pid = app.processIdentifier
        if pid == ProcessInfo.processInfo.processIdentifier {
            return .failure(ScreenFailure(ScreenLogic.errNoWindow, "Harbor is in front; there is no other app to use."))
        }
        let front = Front(app: app, pid: pid, name: app.localizedName ?? "", bundleID: app.bundleIdentifier ?? "")
        if let reason = ScreenLogic.floorReason(bundleID: front.bundleID, appName: front.name,
                                                harborBundleID: harborBundleID) {
            return .failure(ScreenFailure(ScreenLogic.errBlocked, reason))
        }
        return .success(front)
    }

    /// The never list for an app by pid and, for System Settings, the window's titles.
    static func floorCheck(pid: pid_t, window: AXUIElement?) -> ScreenFailure? {
        if pid == ProcessInfo.processInfo.processIdentifier {
            return ScreenFailure(ScreenLogic.errBlocked, "Harbor doesn't use its own windows.")
        }
        let app = NSRunningApplication(processIdentifier: pid)
        let name = app?.localizedName ?? "", bundle = app?.bundleIdentifier ?? ""
        if let reason = ScreenLogic.floorReason(bundleID: bundle, appName: name, harborBundleID: harborBundleID) {
            return ScreenFailure(ScreenLogic.errBlocked, reason)
        }
        if ScreenLogic.isSystemSettings(bundleID: bundle, appName: name) {
            let titles = window.map { ScreenAX.settingsTitles(window: $0) } ?? []
            if let reason = ScreenLogic.settingsReason(titles: titles) {
                return ScreenFailure(ScreenLogic.errBlocked, reason)
            }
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
        if state.manualAccessibilityPID == nil { state.manualAccessibilityPID = front.pid }
        Thread.sleep(forTimeInterval: 0.3)
    }

    /// Switches AXManualAccessibility back off for the app this task switched it on for.
    static func restore(_ state: ScreenTaskState) {
        guard let pid = state.manualAccessibilityPID else { return }
        state.manualAccessibilityPID = nil
        guard NSRunningApplication(processIdentifier: pid) != nil else { return }
        let axApp = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        AXUIElementSetAttributeValue(axApp, "AXManualAccessibility" as CFString, kCFBooleanFalse)
    }

    // MARK: Reading

    /// Reads the front window into the snapshot wire dictionary (contract.py
    /// Snapshot.from_wire), or an error dictionary.
    static func snapshot(state: ScreenTaskState, maxNodes: Int?) -> [String: Any] {
        let started = DispatchTime.now().uptimeNanoseconds
        guard AXIsProcessTrusted() else {
            return ScreenLogic.failure(ScreenLogic.errNotPermitted, "Harbor needs Accessibility to use other apps.")
        }
        let front: Front
        switch self.front() {
        case .failure(let failure): return failure.wire
        case .success(let found): front = found
        }
        prepare(front, state: state)
        let axApp = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        guard let window = ScreenAX.frontWindow(of: axApp) else {
            return ScreenLogic.failure(ScreenLogic.errNoWindow, "\(front.name.isEmpty ? "The app in front" : front.name) has no window open.")
        }
        AXUIElementSetMessagingTimeout(window, ScreenLogic.messagingTimeout)
        if let blocked = floorCheck(pid: front.pid, window: window) { return blocked.wire }

        var walk = Walk(state: state, pid: front.pid, cap: ScreenLogic.clampNodes(maxNodes),
                        deadline: started + UInt64(ScreenLogic.walkBudget * 1_000_000_000))

        // The window itself: title, modality, its default and cancel buttons.
        let windowNames = [kAXTitleAttribute as String, kAXSubroleAttribute as String, kAXModalAttribute as String,
                           kAXDefaultButtonAttribute as String, kAXCancelButtonAttribute as String,
                           kAXPositionAttribute as String, kAXSizeAttribute as String, kAXChildrenAttribute as String]
        let w = ScreenAX.batch(window, windowNames)
        let title = ScreenLogic.clean(ScreenAX.text(w[0]) ?? "", limit: ScreenLogic.labelLimit)
        let subrole = ScreenAX.text(w[1]) ?? ""
        var modal = ScreenAX.bool(w[2]) == true || subrole == "AXDialog" || subrole == "AXSystemDialog"
        var defaultButton = ScreenAX.element(w[3]), cancelButton = ScreenAX.element(w[4])
        var clip = CGRect.null
        if let origin = ScreenAX.point(w[5]), let extent = ScreenAX.size(w[6]) {
            clip = CGRect(origin: origin, size: extent)
        }
        let children = (w[7] as? [AnyObject] ?? []).compactMap { ScreenAX.element($0 as CFTypeRef) }
        // An attached sheet is part of the window and makes it modal; its own
        // default and cancel buttons are the ones Return and Escape press.
        for child in children {
            AXUIElementSetMessagingTimeout(child, ScreenLogic.messagingTimeout)
            guard ScreenAX.string(child, kAXRoleAttribute as String) == "AXSheet" else { continue }
            modal = true
            let s = ScreenAX.batch(child, [kAXDefaultButtonAttribute as String, kAXCancelButtonAttribute as String])
            if let d = ScreenAX.element(s[0]) { defaultButton = d }
            if let c = ScreenAX.element(s[1]) { cancelButton = c }
        }
        // A sheet first: it is what the person is looking at.
        let ordered = children.sorted { a, b in
            (ScreenAX.string(a, kAXRoleAttribute as String) == "AXSheet" ? 0 : 1)
                < (ScreenAX.string(b, kAXRoleAttribute as String) == "AXSheet" ? 0 : 1)
        }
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
        let focused = ScreenAX.element(ScreenAX.attr(axApp, kAXFocusedUIElementAttribute as String))
        var defaultID: Int?, cancelID: Int?, focusID: Int?
        if let defaultButton { defaultID = walk.ensure(defaultButton) }
        if let cancelButton { cancelID = walk.ensure(cancelButton) }
        if let focused, ScreenAX.pid(focused) == front.pid { focusID = walk.ensure(focused) }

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

        init(state: ScreenTaskState, pid: pid_t, cap: Int, deadline: UInt64) {
            self.state = state
            self.pid = pid
            self.cap = cap
            self.deadline = deadline
        }

        var goOn: Bool {
            !truncated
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
            }
            let titleElementText: String? = {
                let title = ScreenAX.text(v[B.title.rawValue]) ?? "", description = ScreenAX.text(v[B.description.rawValue]) ?? ""
                guard title.isEmpty, description.isEmpty, let titleElement = ScreenAX.element(v[B.titleElement.rawValue]) else { return nil }
                AXUIElementSetMessagingTimeout(titleElement, ScreenLogic.messagingTimeout)
                return ScreenAX.string(titleElement, kAXValueAttribute as String)
                    ?? ScreenAX.string(titleElement, kAXTitleAttribute as String)
            }()
            if word == "text" || word == "heading" {
                // Static text says what it says through its value.
                let content = ScreenAX.text(r.rawValue) ?? ""
                r.label = ScreenLogic.chooseLabel(title: content.isEmpty ? ScreenAX.text(v[B.title.rawValue]) : content,
                                                  description: ScreenAX.text(v[B.description.rawValue]),
                                                  titleElement: titleElementText, help: nil)
                r.rawValue = nil
            } else {
                r.label = ScreenLogic.chooseLabel(title: ScreenAX.text(v[B.title.rawValue]),
                                                  description: ScreenAX.text(v[B.description.rawValue]),
                                                  titleElement: titleElementText,
                                                  help: ScreenAX.text(v[B.help.rawValue]))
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
                            ancestors: [String]) -> Bool {
            guard checkLimits() else { return true }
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
                          ancestors: childAncestors) {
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
            state.records[id] = ScreenTaskState.Record(element: el, role: r.role, label: r.label, ancestors: ancestors,
                                                       secure: r.secure, pid: pid)
            nodes.append(node)
            emitted[key] = nodes.count - 1
            return nodes.count - 1
        }

        /// The id of an element that must be in the snapshot, adding it past the
        /// cap when the walk didn't reach it.
        mutating func ensure(_ el: AXUIElement) -> Int? {
            let key = ScreenElementKey(element: el)
            if let index = emitted[key] { return nodes[index].id }
            guard let r = read(el) else { return nil }
            let index = emit(el, key: key, r, parent: nil, depth: 0, inScroll: false, ancestors: [])
            return nodes[index].id
        }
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
        if !fp.isEmpty {
            let v = ScreenAX.batch(el, [kAXRoleAttribute as String, kAXSubroleAttribute as String,
                                        kAXTitleAttribute as String, kAXDescriptionAttribute as String,
                                        kAXHelpAttribute as String, kAXTitleUIElementAttribute as String])
            guard let word = ScreenLogic.roleWord(role: ScreenAX.text(v[0]) ?? "", subrole: ScreenAX.text(v[1]) ?? "") else {
                return .failure(ScreenFailure(ScreenLogic.errStale, "That element has changed."))
            }
            var label: String
            if word == "text" || word == "heading" {
                label = ScreenLogic.chooseLabel(title: ScreenAX.string(el, kAXValueAttribute as String) ?? ScreenAX.text(v[2]),
                                                description: ScreenAX.text(v[3]), titleElement: nil, help: nil)
            } else {
                var titleElementText: String?
                if (ScreenAX.text(v[2]) ?? "").isEmpty, (ScreenAX.text(v[3]) ?? "").isEmpty,
                   let titleElement = ScreenAX.element(v[5]) {
                    AXUIElementSetMessagingTimeout(titleElement, ScreenLogic.messagingTimeout)
                    titleElementText = ScreenAX.string(titleElement, kAXValueAttribute as String)
                        ?? ScreenAX.string(titleElement, kAXTitleAttribute as String)
                }
                label = ScreenLogic.chooseLabel(title: ScreenAX.text(v[2]), description: ScreenAX.text(v[3]),
                                                titleElement: titleElementText, help: ScreenAX.text(v[4]))
            }
            if word == "cell", label.isEmpty { label = record.label }
            if ScreenLogic.fingerprint(role: word, label: label, ancestors: record.ancestors) != fp {
                return .failure(ScreenFailure(ScreenLogic.errStale, "That element has changed since it was read."))
            }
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

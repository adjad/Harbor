import AppKit
import ApplicationServices
import Carbon
import Foundation

/// One `screen_act` request, as the backend sent it (contract.py Action.to_wire
/// plus `observe` and `max_nodes`).
struct ScreenActRequest: Sendable {
    var kind: String
    var id: Int?
    var fp: String
    var text: String
    var combo: String
    var path: [String]
    var direction: String
    var amount: Int
    var app: String
    var observe: Bool
    var maxNodes: Int?

    init(_ payload: [String: Any]) {
        kind = payload["kind"] as? String ?? ""
        id = ScreenActRequest.int(payload["id"])
        fp = payload["fp"] as? String ?? ""
        text = payload["text"] as? String ?? ""
        combo = payload["combo"] as? String ?? ""
        path = (payload["path"] as? [Any] ?? []).compactMap { $0 as? String }
        direction = (payload["direction"] as? String ?? "").lowercased()
        amount = ScreenActRequest.int(payload["amount"]) ?? 1
        app = payload["app"] as? String ?? ""
        observe = payload["observe"] as? Bool ?? false
        maxNodes = ScreenActRequest.int(payload["max_nodes"])
    }

    static func int(_ value: Any?) -> Int? {
        if value is Bool { return nil }
        if let i = value as? Int { return i }
        if let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() { return n.intValue }
        return nil
    }
}

// App control's actions (docs/plans/2026-12-18-app-control.md). Runs on
// ScreenBridge's serial queue. Every action checks, in order: Accessibility,
// that the person isn't using the Mac, the never list, and that the element is
// still the one that was shown; then it highlights the target, acts, waits for
// the window to settle and answers.
enum ScreenActor {
    /// When Harbor last posted an event of its own (systemUptime), so the
    /// "person took over" check doesn't mistake it for theirs. Queue-confined.
    private static var lastPostedAt: Double?

    static func perform(_ request: ScreenActRequest, state: ScreenTaskState) -> [String: Any] {
        guard AXIsProcessTrusted() else {
            return ScreenLogic.failure(ScreenLogic.errNotPermitted, "Harbor needs Accessibility to use other apps.")
        }
        guard ["press", "set", "key", "menu", "scroll", "open"].contains(request.kind) else {
            return ScreenLogic.failure(ScreenLogic.errFailed, "Harbor can't do \"\(ScreenLogic.clean(request.kind, limit: 20))\" in an app.")
        }
        if personTookOver(state: state) {
            return ScreenLogic.failure(ScreenLogic.errUserActive, "You're using the Mac")
        }
        state.actions += 1

        let outcome: Outcome
        switch request.kind {
        case "press": outcome = press(request, state: state)
        case "set": outcome = set(request, state: state)
        case "key": outcome = key(request, state: state)
        case "menu": outcome = menu(request, state: state)
        case "scroll": outcome = scroll(request, state: state)
        default: outcome = open(request)
        }

        var answer: [String: Any]
        switch outcome {
        case .done(let settledMS, let extra):
            answer = ["ok": true, "settled_ms": settledMS]
            answer.merge(extra) { mine, _ in mine }
        case .failed(let failure, let settledMS):
            answer = failure.wire
            answer["settled_ms"] = settledMS
        }
        let refused = [ScreenLogic.errBlocked, ScreenLogic.errNotPermitted].contains(answer["error"] as? String ?? "")
        if request.observe, !refused {
            answer["snapshot"] = ScreenTree.snapshot(state: state, maxNodes: request.maxNodes)
        }
        return answer
    }

    // MARK: The person takes over

    /// When Harbor's own windows last received each kind of input
    /// (systemUptime), recorded by a local event monitor on the main thread.
    private static let harborInputLock = NSLock()
    private static var harborInputAt: [ScreenLogic.InputKind: Double] = [:]
    private static var monitorInstalled = false

    /// Installs, once, the monitor that notes input Harbor's own windows get
    /// (a click on a card, typing in the panel). Call on the main thread.
    static func installInputMonitor() {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { installInputMonitor() }
            return
        }
        guard !monitorInstalled else { return }
        monitorInstalled = true
        let mask: NSEvent.EventTypeMask = [.keyDown, .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel]
        _ = NSEvent.addLocalMonitorForEvents(matching: mask) { event in
            let kind: ScreenLogic.InputKind
            switch event.type {
            case .keyDown: kind = .key
            case .scrollWheel: kind = .scroll
            default: kind = .click
            }
            harborInputLock.lock()
            harborInputAt[kind] = event.timestamp
            harborInputLock.unlock()
            return event
        }
    }

    /// Whether the person took over since Harbor's last answer or own event:
    /// a key press, a click or a scroll, each read separately from the system
    /// (pointer movement does not count), not aimed at Harbor.
    private static func personTookOver(state: ScreenTaskState) -> Bool {
        let now = ProcessInfo.processInfo.systemUptime
        func since(_ type: CGEventType) -> Double {
            CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: type)
        }
        let secondsSince: [ScreenLogic.InputKind: Double] = [
            .key: since(.keyDown),
            .click: min(since(.leftMouseDown), since(.rightMouseDown), since(.otherMouseDown)),
            .scroll: since(.scrollWheel),
        ]
        let aimed = aimedAtHarbor(secondsSince: secondsSince, now: now)
        return ScreenLogic.userTookOver(secondsSince: secondsSince, aimedAtHarbor: aimed, now: now,
                                        lastPostedAt: lastPostedAt, lastAnswerAt: state.lastAnswerAt,
                                        firstAction: state.actions == 0)
    }

    /// Per kind of input, whether it went to Harbor: Harbor's own windows
    /// received it at that moment, or, as it stands now, a key press while a
    /// Harbor window is the key window, and a click or scroll with the pointer
    /// inside a visible Harbor window that takes the mouse (the highlight
    /// doesn't).
    private static func aimedAtHarbor(secondsSince: [ScreenLogic.InputKind: Double],
                                      now: Double) -> [ScreenLogic.InputKind: Bool] {
        harborInputLock.lock()
        let received = harborInputAt
        harborInputLock.unlock()
        let (keyWindow, pointerInside): (Bool, Bool) = DispatchQueue.main.sync {
            let key = NSApp.keyWindow?.isVisible == true
            let pointer = NSEvent.mouseLocation
            let inside = NSApp.windows.contains { window in
                window.isVisible && !window.ignoresMouseEvents && window.frame.contains(pointer)
            }
            return (key, inside)
        }
        var aimed: [ScreenLogic.InputKind: Bool] = [:]
        for kind in ScreenLogic.InputKind.allCases {
            let inputAt = now - (secondsSince[kind] ?? .infinity)
            let byEvent = ScreenLogic.harborReceived(lastHarborEventAt: received[kind], inputAt: inputAt)
            aimed[kind] = byEvent || (kind == .key ? keyWindow : pointerInside)
        }
        return aimed
    }

    private enum Outcome {
        /// Done, with the milliseconds it took to settle and extra answer keys.
        case done(Int, [String: Any] = [:])
        case failed(ScreenFailure, Int)

        static func fail(_ code: String, _ detail: String) -> Outcome { .failed(ScreenFailure(code, detail), 0) }
    }

    // MARK: Resolving the target

    /// The element behind the request's id, checked against the never list.
    private static func target(_ request: ScreenActRequest, state: ScreenTaskState) -> Result<ScreenTaskState.Record, ScreenFailure> {
        guard let id = request.id else {
            return .failure(ScreenFailure(ScreenLogic.errNotFound, "No element was named."))
        }
        let resolved = ScreenTree.resolve(id, fp: request.fp, state: state)
        guard case .success(let record) = resolved else { return resolved }
        // The element's process now must be the last snapshot's app or one its
        // walk accepted: an element from an earlier window is not acted on.
        let owner = ScreenAX.pid(record.element)
        if let problem = ScreenLogic.elementBindingProblem(ownerPID: owner, snapshotPID: state.snapshotPID,
                                                           accepted: state.acceptedPIDs) {
            return .failure(ScreenFailure(ScreenLogic.errStale, problem))
        }
        // The never list, by the resolved app of the process that owns the
        // element now, checked on every action.
        if let blocked = ScreenTree.floorCheck(pid: owner ?? record.pid) {
            return .failure(blocked)
        }
        return .success(record)
    }

    /// The app in front, checked against the never list (for key, menu and
    /// scroll without an element): ScreenTree.front() refuses a front app, or
    /// an app holding the keyboard, that is on it.
    private static func frontTarget() -> Result<ScreenTree.Front, ScreenFailure> {
        ScreenTree.front()
    }

    /// The app in front, checked against the never list and bound to the last
    /// snapshot: `stale` unless it, and the app holding the keyboard, are the
    /// app that snapshot was read from (for key, menu and window-level scroll).
    private static func boundFront(state: ScreenTaskState) -> Result<ScreenTree.Front, ScreenFailure> {
        let found = frontTarget()
        guard case .success(let front) = found else { return found }
        if let problem = ScreenLogic.frontBindingProblem(snapshotPID: state.snapshotPID, frontPID: front.pid,
                                                         keyboardPID: ScreenTree.keyboardPID()) {
            return .failure(ScreenFailure(ScreenLogic.errStale, problem))
        }
        return .success(front)
    }

    private static func highlight(_ element: AXUIElement) {
        guard let frame = ScreenAX.frame(element), frame.width > 0, frame.height > 0 else { return }
        Task { @MainActor in ScreenHighlight.show(axFrame: frame) }
    }

    // MARK: press

    private static func press(_ request: ScreenActRequest, state: ScreenTaskState) -> Outcome {
        let record: ScreenTaskState.Record
        switch target(request, state: state) {
        case .failure(let failure): return .failed(failure, 0)
        case .success(let found): record = found
        }
        if record.secure { return .fail(ScreenLogic.errBlocked, "Harbor never uses password fields.") }
        let el = record.element
        if ScreenAX.bool(ScreenAX.attr(el, kAXEnabledAttribute as String)) == false {
            return .fail(ScreenLogic.errFailed, "That control is turned off right now.")
        }
        let actions = ScreenAX.actions(el)
        guard let action = ScreenLogic.pressActions.first(where: { actions.contains($0) }) else {
            return .fail(ScreenLogic.errFailed, "That element can't be pressed.")
        }
        highlight(el)
        let settler = ScreenSettler(pid: record.pid)
        // A press that opens a modal can keep the app from answering: give it a
        // second, and take "cannot complete" as pressed.
        AXUIElementSetMessagingTimeout(el, 1.0)
        let error = AXUIElementPerformAction(el, action as CFString)
        AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
        let settled = settler.wait()
        if error == .success || error == .cannotComplete { return .done(settled) }
        return .failed(ScreenFailure(ScreenLogic.errFailed, "The app didn't accept the press."), settled)
    }

    // MARK: set

    private static func set(_ request: ScreenActRequest, state: ScreenTaskState) -> Outcome {
        let record: ScreenTaskState.Record
        switch target(request, state: state) {
        case .failure(let failure): return .failed(failure, 0)
        case .success(let found): record = found
        }
        if record.secure { return .fail(ScreenLogic.errBlocked, "Harbor never types into password fields.") }
        guard ScreenLogic.textLikeRoles.contains(record.role) else {
            return .fail(ScreenLogic.errFailed, "That element doesn't take text.")
        }
        guard request.text.count <= ScreenLogic.textLimit else {
            return .fail(ScreenLogic.errFailed, "That text is longer than Harbor types at once (4,000 characters).")
        }
        let el = record.element
        // Checked again on the live element: a field can turn secure.
        let roles = ScreenAX.batch(el, [kAXRoleAttribute as String, kAXSubroleAttribute as String])
        if ScreenLogic.isSecure(role: ScreenAX.text(roles[0]) ?? "", subrole: ScreenAX.text(roles[1]) ?? "") {
            return .fail(ScreenLogic.errBlocked, "Harbor never types into password fields.")
        }
        highlight(el)
        let settler = ScreenSettler(pid: record.pid)
        AXUIElementSetMessagingTimeout(el, 1.0)
        defer { AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout) }
        let text = request.text
        _ = AXUIElementSetAttributeValue(el, kAXValueAttribute as CFString, text as CFString)
        Thread.sleep(forTimeInterval: 0.06)
        if holds(el, text) { return .done(settler.wait()) }

        // The app ignored the value. Typing key by key is the fallback, and
        // the person's clipboard is never involved: an app that handles the
        // keys late can only ever get the text Harbor was told to type.
        if let refusal = ScreenLogic.typingRefusal(text) ?? ScreenLogic.typingLengthRefusal(text) {
            return .failed(ScreenFailure(ScreenLogic.errFailed, refusal), settler.wait())
        }
        guard let chunks = ScreenLogic.typingChunks(text) else {
            return .failed(ScreenFailure(ScreenLogic.errFailed, "That text has a character Harbor can't type."), settler.wait())
        }
        // Focus the field; then select all and type, only while the field itself
        // has the keyboard in the app in front and no password field does.
        AXUIElementSetAttributeValue(el, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        Thread.sleep(forTimeInterval: 0.08)
        if let problem = typingProblem(el, pid: record.pid) {
            return .failed(problem, settler.wait())
        }
        // From here on, any key press, click or scroll the person makes means
        // they took over; Harbor's own posted keys must not count (see below).
        let typingFrom = ProcessInfo.processInfo.systemUptime
        post(keyCode: keyCode(for: "a", fallback: 0x00), flags: .maskCommand, pid: record.pid)
        Thread.sleep(forTimeInterval: 0.05)
        if chunks.isEmpty {
            post(keyCode: 0x33, flags: [], pid: record.pid)
        }
        for chunk in chunks {
            // Checked before every piece: if the field lost the keyboard, the
            // rest is not typed anywhere.
            if let problem = typingProblem(el, pid: record.pid) {
                return .failed(problem, settler.wait())
            }
            if hardwareInput(since: typingFrom) {
                return .failed(ScreenFailure(ScreenLogic.errUserActive, "You're using the Mac"), settler.wait())
            }
            typeChunk(chunk, pid: record.pid)
        }
        let started = ProcessInfo.processInfo.systemUptime
        while !holds(el, text), ProcessInfo.processInfo.systemUptime - started < 1.5 {
            Thread.sleep(forTimeInterval: 0.05)
        }
        let settled = settler.wait()
        if holds(el, text) { return .done(settled) }
        return .failed(ScreenFailure(ScreenLogic.errFailed, "The app didn't take the text."), settled)
    }

    /// Whether the person pressed a key, clicked or scrolled since `start`
    /// (systemUptime), read from the HID system state, which records input
    /// from hardware. Events Harbor posts with `postToPid` are synthetic and
    /// are not expected to reset these times. That is unverified without a
    /// real app; if they did reset them, typing would stop after its first
    /// piece with `user_active` (safe, not silent), and this would show at once.
    private static func hardwareInput(since start: Double) -> Bool {
        func since(_ type: CGEventType) -> Double {
            CGEventSource.secondsSinceLastEventType(.hidSystemState, eventType: type)
        }
        let secondsSince: [ScreenLogic.InputKind: Double] = [
            .key: since(.keyDown),
            .click: min(since(.leftMouseDown), since(.rightMouseDown), since(.otherMouseDown)),
            .scroll: since(.scrollWheel),
        ]
        return ScreenLogic.inputSince(secondsSince: secondsSince, now: ProcessInfo.processInfo.systemUptime, start: start)
    }

    /// Why Harbor must not type into `el` now, or nil: the app is no longer in
    /// front, the field (or something inside it) no longer has the keyboard,
    /// or a password field has it.
    private static func typingProblem(_ el: AXUIElement, pid: pid_t) -> ScreenFailure? {
        if IsSecureEventInputEnabled() {
            return ScreenFailure(ScreenLogic.errBlocked, "A password field has the keyboard; Harbor doesn't type there.")
        }
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            return ScreenFailure(ScreenLogic.errStale, "A different app came to the front; Harbor stopped typing.")
        }
        guard holdsFocus(el, pid: pid) else {
            return ScreenFailure(ScreenLogic.errStale, "That field doesn't have the keyboard; Harbor stopped typing.")
        }
        return nil
    }

    /// Types `chunk` (at most ScreenLogic.typingChunkUnits UTF-16 units, whole
    /// grapheme clusters) into `pid` as one Unicode key press, down and up,
    /// marked as Harbor's own input.
    private static func typeChunk(_ chunk: String, pid: pid_t) {
        let units = Array(chunk.utf16)
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: down) else { continue }
            event.flags = []
            units.withUnsafeBufferPointer { buffer in
                event.keyboardSetUnicodeString(stringLength: buffer.count, unicodeString: buffer.baseAddress)
            }
            event.postToPid(pid)
            lastPostedAt = ProcessInfo.processInfo.systemUptime
        }
        Thread.sleep(forTimeInterval: 0.015)
        lastPostedAt = ProcessInfo.processInfo.systemUptime
    }

    /// Whether the app's focused element is `el` or inside it (a web field
    /// focuses an inner element), and is not a password field.
    private static func holdsFocus(_ el: AXUIElement, pid: pid_t) -> Bool {
        let axApp = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        guard let focused = ScreenAX.focusedElement(of: axApp, pid: pid) else { return false }
        let roles = ScreenAX.batch(focused, [kAXRoleAttribute as String, kAXSubroleAttribute as String])
        if ScreenLogic.isSecure(role: ScreenAX.text(roles[0]) ?? "", subrole: ScreenAX.text(roles[1]) ?? "") { return false }
        var current: AXUIElement? = focused
        for _ in 0..<4 {
            guard let candidate = current else { return false }
            if CFEqual(candidate, el) { return true }
            AXUIElementSetMessagingTimeout(candidate, ScreenLogic.messagingTimeout)
            current = ScreenAX.element(ScreenAX.attr(candidate, kAXParentAttribute as String))
        }
        return false
    }

    /// Whether the field now holds exactly `text` (line endings aside).
    private static func holds(_ el: AXUIElement, _ text: String) -> Bool {
        let now = ScreenAX.text(ScreenAX.attr(el, kAXValueAttribute as String)) ?? ""
        let norm = { (s: String) in s.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n") }
        return norm(now) == norm(text)
    }

    // MARK: key

    private static func key(_ request: ScreenActRequest, state: ScreenTaskState) -> Outcome {
        guard let combo = ScreenLogic.parseCombo(request.combo) else {
            return .fail(ScreenLogic.errFailed, "Harbor doesn't know the key \"\(ScreenLogic.clean(request.combo, limit: 40))\".")
        }
        // A key goes only to the app the backend judged it against.
        let front: ScreenTree.Front
        switch boundFront(state: state) {
        case .failure(let failure): return .failed(failure, 0)
        case .success(let found): front = found
        }
        if IsSecureEventInputEnabled() {
            return .fail(ScreenLogic.errBlocked, "A password field has the keyboard; Harbor doesn't type there.")
        }
        let axApp = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        let focused = ScreenAX.focusedElement(of: axApp, pid: front.pid)
        if let focused {
            let roles = ScreenAX.batch(focused, [kAXRoleAttribute as String, kAXSubroleAttribute as String])
            if ScreenLogic.isSecure(role: ScreenAX.text(roles[0]) ?? "", subrole: ScreenAX.text(roles[1]) ?? "") {
                return .fail(ScreenLogic.errBlocked, "A password field has the keyboard; Harbor doesn't type there.")
            }
        }
        // Return, Enter and Space act on what the backend judged: the focused
        // element and the default button of the last snapshot it was sent.
        // Anything different now is stale, and nothing is posted.
        if ScreenLogic.isJudgedKey(combo) {
            let window = ScreenAX.frontWindow(of: axApp)
            let defaultButton = window.flatMap { ScreenAX.windowButtons($0).defaultButton }
            let now = ScreenLogic.KeyTarget(pid: front.pid,
                                            focus: focused.map { ScreenElementKey(element: $0) },
                                            defaultButton: defaultButton.map { ScreenElementKey(element: $0) })
            if let problem = ScreenLogic.judgedKeyProblem(last: state.keyTarget, now: now) {
                return .fail(ScreenLogic.errStale, problem)
            }
        }
        var flags: CGEventFlags = []
        if combo.command { flags.insert(.maskCommand) }
        if combo.shift { flags.insert(.maskShift) }
        if combo.option { flags.insert(.maskAlternate) }
        if combo.control { flags.insert(.maskControl) }
        let code = combo.character.map { keyCode(for: $0, fallback: combo.keyCode) } ?? combo.keyCode
        let settler = ScreenSettler(pid: front.pid)
        post(keyCode: code, flags: flags, pid: front.pid)
        return .done(settler.wait())
    }

    /// Posts one key press (down and up) to `pid`, never to whatever is in front.
    private static func post(keyCode: CGKeyCode, flags: CGEventFlags, pid: pid_t) {
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: keyCode, keyDown: down) else { continue }
            event.flags = flags
            event.postToPid(pid)
            lastPostedAt = ProcessInfo.processInfo.systemUptime
            Thread.sleep(forTimeInterval: 0.02)
        }
        lastPostedAt = ProcessInfo.processInfo.systemUptime
    }

    /// The key code that types `character` in the current keyboard layout, else
    /// the US layout's. The layout is read on the main thread, as Text Input
    /// Sources requires.
    private static func keyCode(for character: Character, fallback: CGKeyCode) -> CGKeyCode {
        let wanted = Character(String(character).lowercased())
        let code: CGKeyCode? = DispatchQueue.main.sync { layoutKeyCodes()[wanted] }
        return code ?? ScreenLogic.usKeyCodes[wanted] ?? fallback
    }

    private static func layoutKeyCodes() -> [Character: CGKeyCode] {
        guard let source = TISCopyCurrentKeyboardLayoutInputSource()?.takeRetainedValue(),
              let pointer = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else { return [:] }
        let data = Unmanaged<CFData>.fromOpaque(pointer).takeUnretainedValue() as Data
        var table: [Character: CGKeyCode] = [:]
        data.withUnsafeBytes { raw in
            guard let layout = raw.baseAddress?.assumingMemoryBound(to: UCKeyboardLayout.self) else { return }
            for code in 0..<128 {
                var dead: UInt32 = 0
                var length = 0
                var chars = [UniChar](repeating: 0, count: 4)
                let status = UCKeyTranslate(layout, UInt16(code), UInt16(kUCKeyActionDisplay), 0,
                                            UInt32(LMGetKbdType()), OptionBits(kUCKeyTranslateNoDeadKeysMask),
                                            &dead, 4, &length, &chars)
                guard status == noErr, length == 1 else { continue }
                let text = String(utf16CodeUnits: chars, count: length).lowercased()
                guard let character = text.first, character.isLetter || character.isNumber || character.isPunctuation
                        || character.isSymbol, table[character] == nil else { continue }
                table[character] = CGKeyCode(code)
            }
        }
        return table
    }

    // MARK: menu

    private static func menu(_ request: ScreenActRequest, state: ScreenTaskState) -> Outcome {
        let path = request.path.map { $0.trimmingCharacters(in: .whitespaces) }
        guard !path.isEmpty, path.count <= 6, !path.contains(where: { $0.isEmpty }) else {
            return .fail(ScreenLogic.errFailed, "A menu path needs one to six titles.")
        }
        if let refusal = ScreenLogic.menuPathRefusal(path) {
            return .fail(ScreenLogic.errBlocked, refusal)
        }
        let front: ScreenTree.Front
        switch boundFront(state: state) {
        case .failure(let failure): return .failed(failure, 0)
        case .success(let found): front = found
        }
        let axApp = AXUIElementCreateApplication(front.pid)
        AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
        guard let bar = ScreenAX.element(ScreenAX.attr(axApp, kAXMenuBarAttribute as String)) else {
            return .fail(ScreenLogic.errNotFound, "\(front.name) has no menu bar Harbor can read.")
        }
        var items = ScreenAX.children(bar)
        var current: AXUIElement?
        var matched: [String] = []
        for (level, wanted) in path.enumerated() {
            let titles = items.map { item -> String in
                AXUIElementSetMessagingTimeout(item, ScreenLogic.messagingTimeout)
                return ScreenAX.string(item, kAXTitleAttribute as String) ?? ""
            }
            guard let index = ScreenLogic.menuMatch(wanted, in: titles) else {
                return .fail(ScreenLogic.errNotFound, ScreenLogic.menuMissingDetail(wanted, titles: titles))
            }
            // The menu bar's first item is always the Apple menu, whatever its title.
            if level == 0, index == 0 {
                return .fail(ScreenLogic.errBlocked, "Harbor never uses the Apple menu.")
            }
            if ScreenLogic.menuForm(titles[index]) == "services" {
                return .fail(ScreenLogic.errBlocked, "Harbor never uses the Services menu.")
            }
            current = items[index]
            matched.append(ScreenLogic.clip(titles[index], limit: 200))
            if level < path.count - 1 {
                // A menu bar item or a submenu item holds one AXMenu with the items.
                let menu = ScreenAX.children(items[index]).first {
                    ScreenAX.string($0, kAXRoleAttribute as String) == "AXMenu"
                }
                items = menu.map { ScreenAX.children($0) } ?? []
            }
        }
        guard let item = current else { return .fail(ScreenLogic.errNotFound, "No such menu item.") }
        if ScreenAX.bool(ScreenAX.attr(item, kAXEnabledAttribute as String)) == false {
            return .fail(ScreenLogic.errFailed, "That menu item is turned off right now.")
        }
        let settler = ScreenSettler(pid: front.pid)
        AXUIElementSetMessagingTimeout(item, 1.0)
        let actions = ScreenAX.actions(item)
        let action = ScreenLogic.pressActions.first(where: { actions.contains($0) }) ?? "AXPress"
        let error = AXUIElementPerformAction(item, action as CFString)
        let settled = settler.wait()
        if error == .success || error == .cannotComplete { return .done(settled, ["matched": matched]) }
        return .failed(ScreenFailure(ScreenLogic.errFailed, "The app didn't accept that menu item."), settled)
    }

    // MARK: scroll

    private static func scroll(_ request: ScreenActRequest, state: ScreenTaskState) -> Outcome {
        guard ["up", "down", "left", "right"].contains(request.direction) else {
            return .fail(ScreenLogic.errFailed, "Scroll needs a direction: up, down, left or right.")
        }
        let amount = max(1, min(10, request.amount))
        var candidate: AXUIElement?
        let pid: pid_t
        var shown: AXUIElement?
        if request.id != nil {
            let record: ScreenTaskState.Record
            switch target(request, state: state) {
            case .failure(let failure): return .failed(failure, 0)
            case .success(let found): record = found
            }
            pid = record.pid
            shown = record.element
            candidate = scrollArea(containing: record.element)
        } else {
            let front: ScreenTree.Front
            switch boundFront(state: state) {
            case .failure(let failure): return .failed(failure, 0)
            case .success(let found): front = found
            }
            pid = front.pid
            let axApp = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
            if let focused = ScreenAX.focusedElement(of: axApp, pid: pid) {
                candidate = scrollArea(containing: focused)
            }
            if candidate == nil, let window = ScreenAX.frontWindow(of: axApp) { candidate = firstScrollArea(in: window) }
        }
        guard let area = candidate else { return .fail(ScreenLogic.errNotFound, "There is nothing to scroll here.") }
        highlight(shown ?? area)
        let settler = ScreenSettler(pid: pid)

        // 1. The scroll area's own page actions.
        if let action = ScreenLogic.pageAction(request.direction), ScreenAX.actions(area).contains(action) {
            var ok = true
            for _ in 0..<amount where AXUIElementPerformAction(area, action as CFString) != .success { ok = false; break }
            if ok { return .done(settler.wait()) }
        }
        // 2. The scroll bar's page parts.
        let vertical = request.direction == "up" || request.direction == "down"
        let barName = vertical ? kAXVerticalScrollBarAttribute as String : kAXHorizontalScrollBarAttribute as String
        if let bar = ScreenAX.element(ScreenAX.attr(area, barName)) {
            let wantedSub = (request.direction == "down" || request.direction == "right") ? "AXIncrementPage" : "AXDecrementPage"
            if let part = ScreenAX.children(bar).first(where: { ScreenAX.string($0, kAXSubroleAttribute as String) == wantedSub }),
               ScreenAX.actions(part).contains("AXPress") {
                var ok = true
                for _ in 0..<amount where AXUIElementPerformAction(part, "AXPress" as CFString) != .success { ok = false; break }
                if ok { return .done(settler.wait()) }
            }
        }
        // 3. A scroll-wheel event at the area's centre, posted to its app.
        guard let frame = ScreenAX.frame(area), frame.width > 0, frame.height > 0,
              let deltas = ScreenLogic.wheelDeltas(direction: request.direction, amount: amount, size: frame.size) else {
            return .fail(ScreenLogic.errFailed, "That area can't be scrolled.")
        }
        let centre = CGPoint(x: frame.midX, y: frame.midY)
        let steps = 4
        for _ in 0..<steps {
            guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2,
                                      wheel1: deltas.dy / Int32(steps), wheel2: deltas.dx / Int32(steps), wheel3: 0) else { continue }
            event.location = centre
            event.postToPid(pid)
            lastPostedAt = ProcessInfo.processInfo.systemUptime
            Thread.sleep(forTimeInterval: 0.02)
        }
        return .done(settler.wait())
    }

    /// The element itself when it is a scroll area, else its nearest scroll-area ancestor.
    private static func scrollArea(containing element: AXUIElement) -> AXUIElement? {
        var current: AXUIElement? = element
        for _ in 0..<16 {
            guard let el = current else { return nil }
            AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
            let role = ScreenAX.string(el, kAXRoleAttribute as String) ?? ""
            if role == "AXScrollArea" { return el }
            if role == "AXWindow" || role == "AXApplication" { return nil }
            current = ScreenAX.element(ScreenAX.attr(el, kAXParentAttribute as String))
        }
        return nil
    }

    private static func firstScrollArea(in window: AXUIElement) -> AXUIElement? {
        var queue = [window]
        var visited = 0
        while !queue.isEmpty, visited < 400 {
            let el = queue.removeFirst()
            visited += 1
            AXUIElementSetMessagingTimeout(el, ScreenLogic.messagingTimeout)
            if ScreenAX.string(el, kAXRoleAttribute as String) == "AXScrollArea" { return el }
            queue.append(contentsOf: ScreenAX.children(el))
        }
        return nil
    }

    // MARK: open

    private static func open(_ request: ScreenActRequest) -> Outcome {
        // A name or a bundle id only: never a path, a URL or a document.
        let query: String, byBundleID: Bool
        switch ScreenLogic.openQuery(request.app) {
        case .empty: return .fail(ScreenLogic.errNotFound, "No app was named.")
        case .refused(let reason): return .fail(ScreenLogic.errBlocked, reason)
        case .name(let name): query = name; byBundleID = false
        case .bundleID(let id): query = id; byBundleID = true
        }
        let started = ProcessInfo.processInfo.systemUptime
        let me = ProcessInfo.processInfo.processIdentifier
        var running = NSWorkspace.shared.runningApplications.first { app in
            guard app.activationPolicy == .regular, app.processIdentifier != me else { return false }
            if byBundleID { return (app.bundleIdentifier ?? "").lowercased() == query.lowercased() }
            return ScreenLogic.appMatches(query, name: app.localizedName ?? "", bundleID: app.bundleIdentifier ?? "")
        }
        let appURL: URL? = running?.bundleURL ?? (running == nil ? applicationURL(query, byBundleID: byBundleID) : nil)
        let notFound = "Harbor can't find an app called \"\(ScreenLogic.clean(query, limit: 60))\"."
        if running == nil {
            // Only an application bundle is ever opened.
            guard let found = appURL, found.pathExtension.lowercased() == "app" else {
                return .fail(ScreenLogic.errNotFound, notFound)
            }
        }
        let bundle = appURL.flatMap { Bundle(url: $0) }
        let bundleID = running?.bundleIdentifier ?? bundle?.bundleIdentifier ?? ""
        guard !bundleID.isEmpty else { return .fail(ScreenLogic.errNotFound, notFound) }
        // The never list, by the resolved bundle id and every name the app goes by.
        var names = [query, running?.localizedName ?? ""]
        for key in ["CFBundleName", "CFBundleDisplayName"] {
            if let name = bundle?.object(forInfoDictionaryKey: key) as? String { names.append(name) }
        }
        if let found = appURL { names.append(found.deletingPathExtension().lastPathComponent) }
        let name = running?.localizedName ?? (bundle?.object(forInfoDictionaryKey: "CFBundleName") as? String)
            ?? appURL?.deletingPathExtension().lastPathComponent ?? query
        if let reason = ScreenLogic.floorReason(bundleID: bundleID, appNames: names, harborBundleID: ScreenTree.harborBundleID) {
            return .fail(ScreenLogic.errBlocked, reason)
        }

        if let app = running {
            DispatchQueue.main.sync { _ = app.activate(options: []) }
        } else if let launchURL = appURL {
            let done = DispatchSemaphore(value: 0)
            let configuration = NSWorkspace.OpenConfiguration()
            configuration.activates = true
            final class Box: @unchecked Sendable { var app: NSRunningApplication? }
            let box = Box()
            NSWorkspace.shared.openApplication(at: launchURL, configuration: configuration) { app, _ in
                box.app = app
                done.signal()
            }
            _ = done.wait(timeout: .now() + 5)
            running = box.app
        }
        // Up to 5 s in all for it to be in front with a window.
        while ProcessInfo.processInfo.systemUptime - started < 5 {
            if let front = NSWorkspace.shared.frontmostApplication,
               front.bundleIdentifier == bundleID || (running != nil && front.processIdentifier == running?.processIdentifier) {
                let axApp = AXUIElementCreateApplication(front.processIdentifier)
                AXUIElementSetMessagingTimeout(axApp, ScreenLogic.messagingTimeout)
                if ScreenAX.frontWindow(of: axApp) != nil {
                    return .done(Int((ProcessInfo.processInfo.systemUptime - started) * 1000))
                }
            }
            Thread.sleep(forTimeInterval: 0.1)
        }
        return .failed(ScreenFailure(ScreenLogic.errTimeout, "\(name) didn't come to the front with a window."),
                       Int((ProcessInfo.processInfo.systemUptime - started) * 1000))
    }

    /// An installed app's bundle: by bundle id only for a bundle id, else by
    /// name in the usual folders (application bundles only).
    private static func applicationURL(_ query: String, byBundleID: Bool) -> URL? {
        if byBundleID {
            return NSWorkspace.shared.urlForApplication(withBundleIdentifier: query)
        }
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let folders = ["/Applications", "/System/Applications", "/System/Applications/Utilities",
                       "/Applications/Utilities", home + "/Applications", "/System/Library/CoreServices/Applications"]
        for folder in folders {
            guard let names = try? FileManager.default.contentsOfDirectory(atPath: folder) else { continue }
            for entry in names where entry.hasSuffix(".app")
                && ScreenLogic.appMatches(query, name: String(entry.dropLast(4)), bundleID: "") {
                return URL(fileURLWithPath: folder).appendingPathComponent(entry)
            }
        }
        return nil
    }
}

/// Waits for an app's window to settle after an action: an AXObserver on the
/// app counts its change notifications, and the wait ends once none has come
/// for 180 ms (after at least 80 ms), or after 2 s (ScreenLogic.settled). No
/// screen capture. Create it before the action, call `wait()` after.
final class ScreenSettler {
    private final class Box {
        var lastChange: Double = 0
    }

    private static let notifications: [String] = [
        kAXValueChangedNotification as String, kAXLayoutChangedNotification as String,
        kAXCreatedNotification as String, kAXUIElementDestroyedNotification as String,
        kAXFocusedUIElementChangedNotification as String, kAXFocusedWindowChangedNotification as String,
        kAXWindowCreatedNotification as String, kAXSheetCreatedNotification as String,
        kAXMenuOpenedNotification as String, kAXMenuClosedNotification as String,
        kAXTitleChangedNotification as String, kAXSelectedRowsChangedNotification as String,
        kAXSelectedChildrenChangedNotification as String, kAXRowCountChangedNotification as String,
        "AXLoadComplete",
    ]

    private var observer: AXObserver?
    private let app: AXUIElement
    private let box = Box()
    private let runLoop = CFRunLoopGetCurrent()

    init(pid: pid_t) {
        app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, ScreenLogic.messagingTimeout)
        var made: AXObserver?
        let callback: AXObserverCallback = { _, _, _, refcon in
            guard let refcon else { return }
            Unmanaged<Box>.fromOpaque(refcon).takeUnretainedValue().lastChange = ProcessInfo.processInfo.systemUptime
        }
        guard AXObserverCreate(pid, callback, &made) == .success, let created = made else { return }
        observer = created
        let refcon = Unmanaged.passUnretained(box).toOpaque()
        for name in Self.notifications {
            _ = AXObserverAddNotification(created, app, name as CFString, refcon)
        }
        CFRunLoopAddSource(runLoop, AXObserverGetRunLoopSource(created), .defaultMode)
    }

    /// Runs this thread's run loop until the app is quiet; the milliseconds waited.
    func wait() -> Int {
        let from = ProcessInfo.processInfo.systemUptime
        while true {
            let now = ProcessInfo.processInfo.systemUptime
            let since = now - max(from, box.lastChange)
            if ScreenLogic.settled(elapsed: now - from, sinceChange: since) { break }
            if observer != nil {
                CFRunLoopRunInMode(.defaultMode, 0.02, true)
            } else {
                Thread.sleep(forTimeInterval: 0.02)
            }
        }
        finish()
        return Int((ProcessInfo.processInfo.systemUptime - from) * 1000)
    }

    private func finish() {
        guard let observer else { return }
        self.observer = nil
        CFRunLoopRemoveSource(runLoop, AXObserverGetRunLoopSource(observer), .defaultMode)
        for name in Self.notifications { _ = AXObserverRemoveNotification(observer, app, name as CFString) }
    }

    deinit { finish() }
}

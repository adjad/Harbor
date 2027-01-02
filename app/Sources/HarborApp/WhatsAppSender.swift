import AppKit
import ApplicationServices
import Foundation

/// Sends one WhatsApp message the person already approved on a confirmation card
/// (send_chat with app "whatsapp"). The service emits `send_whatsapp` with
/// `action_id`, `to` (the chat id) and `text`, and waits for
/// `POST /assistant/action_result` with that action_id, as for
/// OutboundSender.sendMessage.
///
/// WhatsApp has no scripting dictionary and no API for a person's own account. The
/// route is WhatsApp's own link, `whatsapp://send?phone=<digits>&text=<text>`, which
/// opens that person's chat with the text in the compose field, then Return, the
/// key WhatsApp sends with.
///
/// Rules:
/// - IMPORTANT: Return is pressed only after Harbor has seen, through
///   Accessibility, a text field in WhatsApp holding exactly this text, only while
///   WhatsApp is the frontmost app and that field has WhatsApp's keyboard focus,
///   only when no field held that text before the link was opened (else the match
///   can't be tied to the chat the link opened), and only when the open
///   conversation's header names the bound chat (its name as WhatsApp stores it,
///   or its number: `headerMatches`). The header is found by `headerTexts`: the top
///   line of text above the message list in the compose field's column, never
///   anything inside a list or scroll container (so a message bubble can't pass
///   for it). A header that can't be identified, can't be read or names another
///   chat presses nothing. The key goes to WhatsApp's process (postToPid), never to
///   whatever app is in front. What is left is the instant between the last check
///   and the key.
/// - One hard deadline (`Deadline`): the whole send ends within `totalSeconds`,
///   comfortably under the outbox's 45 s wait, and Return is never pressed after
///   `pressBySeconds`. Every wait is cut to it.
/// - One-to-one chats with a phone number only (`<digits>@s.whatsapp.net`). The link
///   cannot name a group, and a privacy id (`@lid`) has no number, so those are
///   refused before WhatsApp is opened. (The service refuses them first too.)
/// - What is posted back never claims more than was seen:
///   - `delivery: "sent"`: after Return, WhatsApp's own store shows an outgoing row
///     with this exact text in this chat, newer than the newest row at the moment
///     Return was pressed
///     (WhatsAppStore.probeSent, the way MessageDeliveryCheck reads chat.db). That
///     row means WhatsApp ACCEPTED it; it may still be queued while offline, so the
///     service never calls it delivered.
///   - `delivery: "wrong_chat"`, with `wrong_chat` (the chat id) and
///     `wrong_chat_name`: when the whole window has passed, a matching new row is
///     in ANOTHER chat and none is in this one (a match elsewhere is provisional
///     until then: WhatsAppStore.settle). The service reports plainly that it was
///     sent to the wrong chat, naming it; never "handed over".
///   - `delivery: "handed_over"`: the text was seen in WhatsApp, and the row didn't
///     show (or Return couldn't be pressed safely). It may sit in WhatsApp unsent.
///   - `delivery: "uncertain"`: WhatsApp was opened but the text never appeared in
///     its compose field; nothing was pressed. The service reports it as unknown.
///   - a refusal before WhatsApp was opened: `ok: false`, `refusal:
///     "checked_before_send"` and a fixed `check` code, with no `status` key. The
///     service decides what that proves (service/assistant/outbox.py); Harbor's
///     error text is never read for it.
/// - ASSUMED, not checked on a real WhatsApp (docs/platforms.md › WhatsApp): that the
///   current Mac app handles `whatsapp://send?phone=&text=` by opening the chat with
///   the text filled in, exposes its compose field to Accessibility with the text
///   as its value, and sends on Return; and that its window shows the message list
///   as a list or scroll container in the compose field's column with the chat's
///   name (or number) as the top line of text above it.
enum WhatsAppSender {
    static let checkedBeforeSend = "checked_before_send"

    /// Why a send stopped before WhatsApp was opened. Fixed codes; the service
    /// writes its own words for each.
    enum Check: String {
        case badTarget = "bad_target"
        case badText = "bad_text"
        case notInstalled = "not_installed"
        case accessibility = "accessibility"
        case busy = "busy"
        case storeUnreadable = "store_unreadable"

        var reason: String {
            switch self {
            case .badTarget: return "Harbor can only send to a WhatsApp chat with a phone number; nothing was sent."
            case .badText: return "The message was empty or too long; nothing was sent."
            case .notInstalled: return "WhatsApp isn't installed on this Mac; nothing was sent."
            case .accessibility:
                return "Harbor needs \(WhatsAppSender.accessibilityName) to press Send in WhatsApp; nothing was sent."
            case .busy: return "Another WhatsApp send was still running; nothing was sent."
            case .storeUnreadable:
                return "Harbor can't read WhatsApp's message store, so it couldn't confirm a send; nothing was sent."
            }
        }
    }

    static let maxChars = 4000
    private static let queue = DispatchQueue(label: "harbor.whatsapp.send", qos: .userInitiated)
    private static let busyLock = NSLock()
    private static var busy = false

    /// The international number of a one-to-one chat id, or nil (groups, `@lid`, anything else).
    static func phone(fromChatID id: String) -> String? {
        let suffix = "@s.whatsapp.net"
        guard id.hasSuffix(suffix) else { return nil }
        let digits = id.dropLast(suffix.count)
        guard (6...15).contains(digits.count), digits.allSatisfy({ $0.isASCII && $0.isNumber }) else { return nil }
        return String(digits)
    }

    /// `whatsapp://send?phone=<digits>&text=<text>`, every reserved character escaped
    /// (a bare "+" or "&" in the text would change it).
    static func sendURL(phone: String, text: String) -> URL? {
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
        guard let encoded = text.addingPercentEncoding(withAllowedCharacters: allowed) else { return nil }
        return URL(string: "whatsapp://send?phone=\(phone)&text=\(encoded)")
    }

    /// One deadline for a whole send (R2): everything ends by `totalSeconds`, and
    /// Return is never pressed after `pressBySeconds`.
    struct Deadline {
        static let totalSeconds: TimeInterval = 30
        static let pressBySeconds: TimeInterval = 22
        let start: Date
        init(start: Date = Date()) { self.start = start }
        var end: Date { start.addingTimeInterval(Self.totalSeconds) }
        var pressBy: Date { start.addingTimeInterval(Self.pressBySeconds) }
        func canPress(at now: Date = Date()) -> Bool { now < pressBy }
        /// Seconds left before Return may no longer be pressed (never negative).
        func untilPressBy(_ now: Date = Date()) -> TimeInterval { max(0, pressBy.timeIntervalSince(now)) }
        func untilEnd(_ now: Date = Date()) -> TimeInterval { max(0, end.timeIntervalSince(now)) }
    }

    /// A name as compared on the header: format and control characters (bidi
    /// overrides, zero-width joiners) removed, whitespace collapsed, case folded.
    static func comparable(_ text: String) -> String {
        let kept = text.unicodeScalars.filter { scalar in
            switch scalar.properties.generalCategory {
            case .control, .format, .privateUse, .surrogate, .unassigned: return false
            default: return true
            }
        }
        return String(String.UnicodeScalarView(kept))
            .split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
            .folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
    }

    /// Whether the conversation header's texts name the bound chat: one of them
    /// is exactly its name (as WhatsApp stores it), or carries exactly its number.
    /// No texts (the header couldn't be read) is never a match.
    static func headerMatches(_ texts: [String], name: String, phone: String) -> Bool {
        let wantedName = comparable(name)
        for text in texts {
            if !wantedName.isEmpty, comparable(text) == wantedName { return true }
            let digits = text.filter { $0.isASCII && $0.isNumber }
            if phone.count >= 6, digits == phone,
               text.allSatisfy({ ($0.isASCII && $0.isNumber) || " +-().\u{00A0}".contains($0) }) { return true }
        }
        return false
    }

    static func send(actionId: String, to: String, text: String, name: String = "") {
        guard !actionId.isEmpty else { return }
        busyLock.lock()
        if busy {
            busyLock.unlock()
            refuse(actionId, .busy)
            return
        }
        busy = true
        busyLock.unlock()
        queue.async {
            defer { busyLock.lock(); busy = false; busyLock.unlock() }
            run(actionId: actionId, to: to, text: text, name: name)
        }
    }

    /// Version-aware Accessibility permission name (matches `PrivacyNames.accessibility`,
    /// inlined so standalone reader gates compile `WhatsAppSender.swift` without `PrivacyNames.swift`).
    private static var accessibilityName: String {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        if v.majorVersion < 27 { return "Accessibility" }
        if v.majorVersion == 27 && v.minorVersion < 3 { return "Device Control and Data Access" }
        return "System & App Protection Override"
    }

    /// Checks global Accessibility trust, plus macOS 27.3+ per-app System & App
    /// Protection Override grants without depending on `Permissions.swift` so
    /// standalone reader contract gates can compile `WhatsAppSender.swift` directly.
    private static func hasAccessibilityAccess(for pid: pid_t?) -> Bool {
        if AXIsProcessTrusted() { return true }
        let v = ProcessInfo.processInfo.operatingSystemVersion
        let hasPerAppOverride = v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 3)
        guard hasPerAppOverride, let pid, pid > 0 else { return false }
        let axApp = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(axApp, 0.35)
        var role: CFTypeRef?
        return AXUIElementCopyAttributeValue(axApp, kAXRoleAttribute as CFString, &role) == .success
    }

    private static func run(actionId: String, to: String, text: String, name: String) {
        let deadline = Deadline()
        let body = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let phone = phone(fromChatID: to) else { return refuse(actionId, .badTarget) }
        guard !body.isEmpty, text.count <= maxChars else { return refuse(actionId, .badText) }
        guard let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: WhatsAppStore.bundleID) else {
            return refuse(actionId, .notInstalled)
        }
        let waPID = NSRunningApplication.runningApplications(withBundleIdentifier: WhatsAppStore.bundleID).first?.processIdentifier
        guard hasAccessibilityAccess(for: waPID) else { return refuse(actionId, .accessibility) }
        guard let url = sendURL(phone: phone, text: text) else { return refuse(actionId, .badText) }

        // A compose field that already holds exactly this text (a draft left in
        // whatever chat is open, say by an earlier send that was only handed over)
        // would match after the link too, whichever chat the link opened: then the
        // match proves nothing, and nothing is pressed.
        let draftAlreadyThere = NSRunningApplication
            .runningApplications(withBundleIdentifier: WhatsAppStore.bundleID)
            .contains { findCompose(pid: $0.processIdentifier, text: body) != nil }

        // The store must be readable before anything is opened, or a sent row
        // could never be checked: then WhatsApp is never opened.
        let storePath = WhatsAppStore.defaultPath
        guard let baseline = WhatsAppStore.newestMessageKey(path: storePath) else {
            return refuse(actionId, .storeUnreadable)
        }

        // From here on WhatsApp may hold the text.
        let config = NSWorkspace.OpenConfiguration()
        config.activates = true
        let opened = DispatchSemaphore(value: 0)
        var launched: NSRunningApplication?
        var openError: Error?
        NSWorkspace.shared.open([url], withApplicationAt: appURL, configuration: config) { app, error in
            launched = app
            openError = error
            opened.signal()
        }
        if opened.wait(timeout: .now() + min(15, deadline.untilPressBy())) == .timedOut {
            return report(actionId, delivery: "uncertain")
        }
        if openError != nil, launched == nil {
            // Launch Services reported an error. It may still have passed the link
            // on, so this proves nothing either way.
            return report(actionId, delivery: "uncertain")
        }
        guard let pid = launched?.processIdentifier
                ?? NSRunningApplication.runningApplications(withBundleIdentifier: WhatsAppStore.bundleID).first?.processIdentifier
        else { return report(actionId, delivery: "uncertain") }

        // The text must show up in WhatsApp's compose field before anything is pressed.
        guard let field = waitForCompose(pid: pid, text: body, timeout: min(10, deadline.untilPressBy())) else {
            return report(actionId, delivery: "uncertain")
        }
        // The same text was already in a field before the link: it can't be told
        // apart from the chat the link opened, so nothing is pressed.
        guard !draftAlreadyThere else { return report(actionId, delivery: "uncertain") }
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            return report(actionId, delivery: "handed_over")
        }
        // The open conversation must be the bound chat: its header names it (or
        // shows its number). Unreadable or another chat: nothing is pressed.
        guard let header = conversationHeaderTexts(pid: pid, field: field),
              headerMatches(header, name: name, phone: phone) else {
            return report(actionId, delivery: "handed_over")
        }
        AXUIElementSetAttributeValue(field, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        // Checked again right before the key: still WhatsApp in front, the field
        // that holds exactly this text is the one with the keyboard (Return goes to
        // WhatsApp's focused element, so a chat clicked in the meantime would get
        // it), it still holds exactly this text, and the deadline has not passed.
        guard deadline.canPress(),
              NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              isFocused(field, pid: pid),
              value(of: field)?.trimmingCharacters(in: .whitespacesAndNewlines) == body else {
            return report(actionId, delivery: "handed_over")
        }
        // Rows counted afterwards must be newer than this moment: the newest key
        // and the time right before the key, so nothing the owner sent earlier
        // (in this chat or another) can be taken for this send.
        let pressKey = WhatsAppStore.newestMessageKey(path: storePath) ?? baseline
        let pressedAt = Date()
        pressReturn(pid: pid)

        // Looked for in EVERY chat until the window ends: the target chat's row
        // wins whenever it appears; another chat's row is the wrong chat only if,
        // at the end, it is there and the target's is not (WhatsAppStore.settle).
        let seen = WhatsAppStore.awaitSent(path: storePath, jid: to, text: body,
                                           since: pressedAt.addingTimeInterval(-1), afterKey: pressKey,
                                           window: max(1, min(10, deadline.untilEnd())))
        switch seen {
        case .found(let status):
            var extra: [String: Any] = ["delivery": "sent"]
            if let status { extra["delivery_status"] = status }
            post(actionId: actionId, ok: true, error: "", extra: extra)
        case .wrongChat(let jid, let other):
            post(actionId: actionId, ok: true, error: "",
                 extra: ["delivery": "wrong_chat", "wrong_chat": String(jid.prefix(200)),
                         "wrong_chat_name": String(other.prefix(200))])
        case .absent, .unreadable:
            report(actionId, delivery: "handed_over")
        }
    }

    // MARK: Accessibility

    private static func value(of element: AXUIElement) -> String? {
        var out: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXValueAttribute as CFString, &out) == .success else { return nil }
        return out as? String
    }

    /// Whether `field` is WhatsApp's focused element right now.
    private static func isFocused(_ field: AXUIElement, pid: pid_t) -> Bool {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 1.0)
        var out: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXFocusedUIElementAttribute as CFString, &out) == .success,
              let focused = out, CFGetTypeID(focused) == AXUIElementGetTypeID() else { return false }
        return CFEqual(focused, field)
    }

    private static func frame(of element: AXUIElement) -> CGRect? {
        var position: CFTypeRef?
        var size: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXPositionAttribute as CFString, &position) == .success,
              AXUIElementCopyAttributeValue(element, kAXSizeAttribute as CFString, &size) == .success,
              let position, let size,
              CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var origin = CGPoint.zero
        var extent = CGSize.zero
        guard AXValueGetValue(position as! AXValue, .cgPoint, &origin),
              AXValueGetValue(size as! AXValue, .cgSize, &extent) else { return nil }
        return CGRect(origin: origin, size: extent)
    }

    private static func strings(of element: AXUIElement) -> [String] {
        var out: [String] = []
        for attribute in [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute] {
            var value: CFTypeRef?
            if AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success,
               let text = value as? String, !text.isEmpty { out.append(String(text.prefix(200))) }
        }
        return out
    }

    /// One element of WhatsApp's focused window as the header check sees it.
    struct HeaderElement: Equatable {
        var role: String
        var frame: CGRect
        /// Inside a list, table, outline, scroll or web area: the chat list or
        /// the message list. Never a header, whatever its text says.
        var inList: Bool
        var texts: [String]
    }

    /// Container roles a message (or a chat in the chat list) lives inside.
    static let listRoles: Set<String> = ["AXScrollArea", "AXList", "AXTable", "AXOutline", "AXWebArea",
                                         "AXCollection", "AXGrid"]
    static let headerRoles: Set<String> = ["AXStaticText", "AXHeading", "AXButton"]

    /// The texts of the open conversation's header, or nil when it can't be told
    /// with confidence (then nothing is pressed). The header is:
    /// - in the compose field's column (not the chat list beside it);
    /// - ABOVE the message list: the outermost list/scroll container in that
    ///   column that ends above the compose field. No such container, no header;
    /// - never inside any list or scroll container, so a message bubble that
    ///   says the chat's name or number can never be taken for it;
    /// - the top line only: the elements whose top is within `headerLineSlack`
    ///   of the topmost candidate (the title; "online" and the like sit below).
    static func headerTexts(_ elements: [HeaderElement], window: CGRect, compose: CGRect) -> [String]? {
        guard compose.width > 0, compose.height > 0 else { return nil }
        let column = compose.minX...compose.maxX
        let lists = elements.filter { element in
            listRoles.contains(element.role) && !element.inList
                && element.frame.minX <= compose.midX && compose.midX <= element.frame.maxX
                && element.frame.maxY <= compose.minY + 1 && element.frame.height > 0
        }
        guard let messages = lists.max(by: { $0.frame.maxY < $1.frame.maxY }) else { return nil }
        let candidates = elements.filter { element in
            headerRoles.contains(element.role) && !element.inList && !element.texts.isEmpty
                && column.contains(element.frame.midX)
                && element.frame.minY >= window.minY && element.frame.maxY <= messages.frame.minY + 1
        }
        guard let top = candidates.map(\.frame.minY).min() else { return nil }
        let line = candidates.filter { $0.frame.minY <= top + headerLineSlack }
        let texts = line.flatMap(\.texts)
        return texts.isEmpty ? nil : texts
    }

    static let headerLineSlack: CGFloat = 6

    /// Reads WhatsApp's focused window into HeaderElements (bounded) and asks
    /// headerTexts. nil when it can't be read.
    static func conversationHeaderTexts(pid: pid_t, field: AXUIElement) -> [String]? {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 1.0)
        var focused: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &focused) == .success,
              let windowRef = focused, CFGetTypeID(windowRef) == AXUIElementGetTypeID() else { return nil }
        let window = windowRef as! AXUIElement
        guard let windowFrame = frame(of: window), let compose = frame(of: field) else { return nil }
        var elements: [HeaderElement] = []
        var queue: [(AXUIElement, Bool)] = [(window, false)]
        var visited = 0
        while !queue.isEmpty && visited < 4000 {
            let (element, inList) = queue.removeFirst()
            visited += 1
            let role = role(of: element) ?? ""
            if let box = frame(of: element), listRoles.contains(role) || headerRoles.contains(role) {
                elements.append(HeaderElement(role: role, frame: box, inList: inList,
                                              texts: headerRoles.contains(role) ? strings(of: element) : []))
            }
            let below = inList || listRoles.contains(role)
            queue.append(contentsOf: children(of: element).map { ($0, below) })
        }
        return headerTexts(elements, window: windowFrame, compose: compose)
    }

    private static func children(of element: AXUIElement) -> [AXUIElement] {
        var out: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &out) == .success else { return [] }
        return out as? [AXUIElement] ?? []
    }

    private static func role(of element: AXUIElement) -> String? {
        var out: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, kAXRoleAttribute as CFString, &out) == .success else { return nil }
        return out as? String
    }

    /// A text field or area in WhatsApp's focused window (else its windows) whose
    /// value is exactly `text`. Bounded: at most 4,000 elements per look.
    static func findCompose(pid: pid_t, text: String) -> AXUIElement? {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 1.0)
        var roots: [AXUIElement] = []
        var focused: CFTypeRef?
        if AXUIElementCopyAttributeValue(app, kAXFocusedWindowAttribute as CFString, &focused) == .success,
           let window = focused, CFGetTypeID(window) == AXUIElementGetTypeID() {
            roots.append(window as! AXUIElement)
        } else {
            var windows: CFTypeRef?
            if AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &windows) == .success {
                roots = windows as? [AXUIElement] ?? []
            }
        }
        var queue = roots
        var visited = 0
        while !queue.isEmpty && visited < 4000 {
            let element = queue.removeFirst()
            visited += 1
            if let role = role(of: element), role == kAXTextAreaRole as String || role == kAXTextFieldRole as String,
               value(of: element)?.trimmingCharacters(in: .whitespacesAndNewlines) == text {
                return element
            }
            queue.append(contentsOf: children(of: element))
        }
        return nil
    }

    private static func waitForCompose(pid: pid_t, text: String, timeout: TimeInterval) -> AXUIElement? {
        let started = Date()
        while Date().timeIntervalSince(started) < timeout {
            if let field = findCompose(pid: pid, text: text) { return field }
            Thread.sleep(forTimeInterval: 0.4)
        }
        return nil
    }

    private static func pressReturn(pid: pid_t) {
        let returnKey: CGKeyCode = 0x24
        for down in [true, false] {
            CGEvent(keyboardEventSource: nil, virtualKey: returnKey, keyDown: down)?.postToPid(pid)
            Thread.sleep(forTimeInterval: 0.05)
        }
    }

    // MARK: results

    private static func refuse(_ actionId: String, _ check: Check) {
        post(actionId: actionId, ok: false, error: check.reason,
             extra: ["refusal": checkedBeforeSend, "check": check.rawValue])
    }

    private static func report(_ actionId: String, delivery: String) {
        post(actionId: actionId, ok: true, error: "", extra: ["delivery": delivery])
    }

    /// The same delivery as OutboundSender's: checked and retried, keyed by action_id.
    /// Never carries a `status` key: the service stamps that itself.
    private static func post(actionId: String, ok: Bool, error: String, extra: [String: Any] = [:]) {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/action_result"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var payload: [String: Any] = ["action_id": actionId, "ok": ok, "error": error]
        payload.merge(extra) { current, _ in current }
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        req.timeoutInterval = 10
        Task.detached(priority: .userInitiated) {
            let delivered = await ResultPost.deliver {
                let (_, response) = try await URLSession.shared.data(for: req)
                return (response as? HTTPURLResponse)?.statusCode ?? 0
            }
            if !delivered { NSLog("%@", "Harbor WhatsApp: the result for an action couldn't be posted") }
        }
    }
}

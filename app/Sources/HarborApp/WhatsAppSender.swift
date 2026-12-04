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
///   WhatsApp is the frontmost app and that field has WhatsApp's keyboard focus, and
///   only when no field held that text before the link was opened (else the match
///   can't be tied to the chat the link opened). Otherwise nothing is pressed. The
///   key goes to WhatsApp's process (postToPid), never to whatever app is in front.
///   What is left is the instant between the last check and the key.
/// - One-to-one chats with a phone number only (`<digits>@s.whatsapp.net`). The link
///   cannot name a group, and a privacy id (`@lid`) has no number, so those are
///   refused before WhatsApp is opened. (The service refuses them first too.)
/// - What is posted back never claims more than was seen:
///   - `delivery: "sent"`: after Return, WhatsApp's own store shows an outgoing row
///     with this exact text in this chat, newer than the newest row before the send
///     (WhatsAppStore.probeSent, the way MessageDeliveryCheck reads chat.db).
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
///   as its value, and sends on Return.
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

        var reason: String {
            switch self {
            case .badTarget: return "Harbor can only send to a WhatsApp chat with a phone number; nothing was sent."
            case .badText: return "The message was empty or too long; nothing was sent."
            case .notInstalled: return "WhatsApp isn't installed on this Mac; nothing was sent."
            case .accessibility: return "Harbor needs Accessibility to press Send in WhatsApp; nothing was sent."
            case .busy: return "Another WhatsApp send was still running; nothing was sent."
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

    static func send(actionId: String, to: String, text: String) {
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
            run(actionId: actionId, to: to, text: text)
        }
    }

    private static func run(actionId: String, to: String, text: String) {
        let body = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let phone = phone(fromChatID: to) else { return refuse(actionId, .badTarget) }
        guard !body.isEmpty, text.count <= maxChars else { return refuse(actionId, .badText) }
        guard let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: WhatsAppStore.bundleID) else {
            return refuse(actionId, .notInstalled)
        }
        guard AXIsProcessTrusted() else { return refuse(actionId, .accessibility) }
        guard let url = sendURL(phone: phone, text: text) else { return refuse(actionId, .badText) }

        // A compose field that already holds exactly this text (a draft left in
        // whatever chat is open, say by an earlier send that was only handed over)
        // would match after the link too, whichever chat the link opened: then the
        // match proves nothing, and nothing is pressed.
        let draftAlreadyThere = NSRunningApplication
            .runningApplications(withBundleIdentifier: WhatsAppStore.bundleID)
            .contains { findCompose(pid: $0.processIdentifier, text: body) != nil }

        // What the store held before: the row looked for afterwards must be newer.
        let storePath = WhatsAppStore.defaultPath
        let baseline = WhatsAppStore.newestMessageKey(path: storePath)
        let since = Date().addingTimeInterval(-2)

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
        if opened.wait(timeout: .now() + 15) == .timedOut {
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
        guard let field = waitForCompose(pid: pid, text: body, timeout: 10) else {
            return report(actionId, delivery: "uncertain")
        }
        // The same text was already in a field before the link: it can't be told
        // apart from the chat the link opened, so nothing is pressed.
        guard !draftAlreadyThere else { return report(actionId, delivery: "uncertain") }
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
            return report(actionId, delivery: "handed_over")
        }
        AXUIElementSetAttributeValue(field, kAXFocusedAttribute as CFString, kCFBooleanTrue)
        // Checked again right before the key: still WhatsApp in front, the field
        // that holds exactly this text is the one with the keyboard (Return goes to
        // WhatsApp's focused element, so a chat clicked in the meantime would get
        // it), and it still holds exactly this text.
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid,
              isFocused(field, pid: pid),
              value(of: field)?.trimmingCharacters(in: .whitespacesAndNewlines) == body else {
            return report(actionId, delivery: "handed_over")
        }
        pressReturn(pid: pid)

        guard let baseline else { return report(actionId, delivery: "handed_over") }
        let seen = WhatsAppStore.awaitSent(path: storePath, jid: to, text: body, since: since, afterKey: baseline)
        if case .found(let status) = seen {
            var extra: [String: Any] = ["delivery": "sent"]
            if let status { extra["delivery_status"] = status }
            return post(actionId: actionId, ok: true, error: "", extra: extra)
        }
        report(actionId, delivery: "handed_over")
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

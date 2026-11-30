import AppKit
import Foundation

// Sends mail and iMessages on the backend's behalf, and reports the outcome
// back. Lives here for the same reason MailReader does: Automation (TCC) is
// per-process, and only Harbor.app has the stable signed identity those grants
// attach to — the Python backend can't drive Mail or Messages at all.
//
// Unlike the calendar events (fire-and-forget, confirmed by the next sync),
// these are REQUEST/RESPONSE: the backend blocks an agent turn waiting for the
// result so it can tell the user "sent" or "that failed" truthfully. Every path
// out of here therefore has to post a result — including the failures. A
// silent return would hang the turn until the backend's timeout and then
// report a misleading "the app didn't respond".
//
// The user has already approved the send on a confirmation card by the time
// this runs; the policy engine treats mail and messages as always-confirm and
// refuses to let them be pre-approved (service/safety/grants.py).
enum OutboundSender {

    // -1743 is macOS itself refusing the Apple Event, before Mail or Messages
    // sees it, so nothing can have been sent. That one case is posted with a
    // fixed code beside the error text. The backend takes the code, never the
    // text, as proof that nothing went out and tells the user which setting
    // to change (service/assistant/outbox.py). Every other failure carries no
    // code and stays "outcome unknown".
    private static func refusal(_ code: Int) -> [String: Any] {
        code == -1743 ? ["refusal": "automation_denied"] : [:]
    }

    // AppleScript string literals; the rules live with the script builders.
    private static func escape(_ s: String) -> String {
        MailActionScript.escape(s)
    }

    static func sendEmail(actionId: String, to: [String], cc: [String],
                          subject: String, body: String) {
        DispatchQueue.global(qos: .userInitiated).async {
            // The script raises when Mail's `send` answers false, so an email
            // Mail refused is never reported as sent.
            let script = MailActionScript.sendEmail(to: to, cc: cc, subject: subject, body: body)
            var err: NSDictionary?
            guard let s = NSAppleScript(source: script) else {
                post(actionId: actionId, ok: false, error: "couldn't build the send script")
                return
            }
            s.executeAndReturnError(&err)
            if let err {
                let code = err[NSAppleScript.errorNumber] as? Int ?? 0
                // -1743 is the TCC "not authorized" code — worth naming
                // explicitly, since "Mail got an error" tells the user nothing
                // about the one thing they can actually fix.
                let reason = code == -1743
                    ? "Mail Automation access isn't granted — allow it in System Settings › Privacy & Security › Automation"
                    : (err[NSAppleScript.errorMessage] as? String ?? "Mail refused the send")
                post(actionId: actionId, ok: false, error: reason, extra: refusal(code))
                return
            }
            post(actionId: actionId, ok: true, error: "")
        }
    }

    /// A short code (3 to 6 digits, like 22821) is never an iMessage address.
    /// Messages accepts an iMessage send to one without an error and then
    /// marks it Not Delivered, so the SMS fallback below never ran for it
    /// (seen on the real app, 2026-11-13).
    static func isShortCode(_ s: String) -> Bool {
        let t = s.trimmingCharacters(in: .whitespaces)
        return (3...6).contains(t.count) && t.allSatisfy(\.isNumber)
    }

    static let noSMSAccount = "no_sms_account"
    static let noTextRelay = "This Mac can't send SMS texts. On your iPhone, turn on Settings › Apps › Messages › Text Message Forwarding for this Mac."

    /// The script for one send, one route only. `viaText` sends through the SMS
    /// account first (the iPhone relays it, as SMS or RCS), or by iMessage when
    /// this Mac has no SMS account. Otherwise iMessage. With `fallback` the
    /// other route is used instead. There is no `try` here on purpose: if Messages
    /// raises an error after it already queued the text, a second route inside
    /// the script would send a second copy. sendMessage runs the fallback only
    /// after the store shows the first send queued nothing.
    static func messageScript(to: String, text: String, shortCode: Bool, viaText: Bool,
                              fallback: Bool = false) -> String {
        if shortCode {
            return """
            tell application "Messages"
                set targetBuddy to "\(escape(to))"
                if (count of (accounts whose service type = SMS)) is 0 then return "\(noSMSAccount)"
                set theService to 1st account whose service type = SMS
                send "\(escape(text))" to participant targetBuddy of theService
            end tell
            """
        }
        if viaText && !fallback {
            return """
            tell application "Messages"
                set targetBuddy to "\(escape(to))"
                if (count of (accounts whose service type = SMS)) is 0 then
                    set theService to 1st account whose service type = iMessage
                else
                    set theService to 1st account whose service type = SMS
                end if
                send "\(escape(text))" to participant targetBuddy of theService
            end tell
            """
        }
        let service = fallback == viaText ? "iMessage" : "SMS"
        return """
        tell application "Messages"
            set targetBuddy to "\(escape(to))"
            set theService to 1st account whose service type = \(service)
            send "\(escape(text))" to participant targetBuddy of theService
        end tell
        """
    }

    /// One run of a Messages script: its result, or the error it raised.
    private static func runMessageScript(_ source: String) -> (out: NSAppleEventDescriptor?, error: NSDictionary?) {
        guard let s = NSAppleScript(source: source) else {
            return (nil, NSDictionary(dictionary: [NSAppleScript.errorMessage: "couldn't build the send script",
                                                   NSAppleScript.errorNumber: 0]))
        }
        var err: NSDictionary?
        let out = s.executeAndReturnError(&err)
        return (err == nil ? out : nil, err)
    }

    /// Errors Messages raises while resolving the service, buddy or participant,
    /// before it queues anything: -1728 "Can't get ..." and -1719 "invalid index".
    private static let lookupFailureCodes: Set<Int> = [-1728, -1719]

    /// macOS holds no answer yet for Harbor scripting Messages. Reads only; never asks.
    private static func messagesNotAskedYet() -> Bool {
        FirstRunPermissions.automationStateNow(of: FirstRunPermissions.messagesAutomationTargets,
                                               item: .messages, ask: false) == .notAsked
    }

    static func sendMessage(actionId: String, to given: String, text: String) {
        DispatchQueue.global(qos: .userInitiated).async {
            // Messages' Automation isn't asked in setup: macOS asks as this first
            // approved send reaches Messages. The panel steps aside so that question
            // isn't under it, and comes back once the send has its answer.
            let firstAsk = messagesNotAskedYet()
            if firstAsk { DispatchQueue.main.async { NotificationCenter.default.post(name: .harborStepAside, object: nil) } }
            defer {
                if firstAsk {
                    _ = messagesNotAskedYet() // remembers the answer the send just got
                    DispatchQueue.main.async { NotificationCenter.default.post(name: .harborStepBack, object: nil) }
                }
            }
            // Messages names phone handles in E.164; "1 (NNN) NNN-NNNN" from
            // Contacts is the same number without its plus sign.
            let to = MessageDeliveryCheck.sendHandle(given)
            let shortCode = isShortCode(to)
            // VERIFIED FAILURE 2026-11-15: a person whose conversation runs on
            // RCS still had an old iMessage handle. The iMessage send below was
            // accepted, then Not Delivered (error 22), and the SMS fallback
            // never ran because nothing raised. So a person whose newest
            // working message went by SMS or RCS is texted that way first.
            let lastService = shortCode ? nil : MessageDeliveryCheck.lastWorkingService(to: to)
            let viaText = lastService == "SMS" || lastService == "RCS"
            // A short code goes by SMS only: iMessage cannot reach it, and an
            // iMessage send to it does not fail here, it fails later in
            // Messages. With no SMS account the script stops before any send.
            // Everyone else: iMessage first, then SMS, because `buddy ... of
            // service ... iMessage` fails outright for a recipient who isn't
            // on iMessage, unless their conversation already runs by text.
            let script = messageScript(to: to, text: text, shortCode: shortCode, viaText: viaText)
            // A few seconds of slack: the row's date is Messages' clock for the send.
            let since = MessageDeliveryCheck.storeDate(Date().addingTimeInterval(-5))
            var result = runMessageScript(script)
            if let err = result.error, !shortCode {
                let code = err[NSAppleScript.errorNumber] as? Int ?? 0
                // Messages can raise an error after it already queued the text.
                // A second route then sends a second copy, so the fallback runs
                // only when the store, readable, shows nothing was queued. A
                // refused Automation permission never reached Messages at all.
                if code != -1743 {
                    switch MessageDeliveryCheck.confirmQueued(to: to, text: text, sinceNs: since) {
                    case .absent:
                        let backup = messageScript(to: to, text: text, shortCode: false,
                                                   viaText: viaText, fallback: true)
                        result = runMessageScript(backup)
                    case .found:
                        // Queued despite the error: read its real state below.
                        result = (out: nil, error: nil)
                    case .unreadable:
                        // Without Full Disk Access the store can't be read. An error
                        // Messages raises while looking up the recipient, buddy or
                        // service means nothing was queued, so the other route is safe,
                        // as it was before the store check existed.
                        if lookupFailureCodes.contains(code) {
                            let backup = messageScript(to: to, text: text, shortCode: false,
                                                       viaText: viaText, fallback: true)
                            result = runMessageScript(backup)
                        } else {
                            // Any other error may have come after the text was queued:
                            // no resend and no claim either way.
                            post(actionId: actionId, ok: true, error: "",
                                 extra: ["delivery": "uncertain"])
                            return
                        }
                    }
                }
            }
            let out = result.out
            let err = result.error
            if let err {
                let code = err[NSAppleScript.errorNumber] as? Int ?? 0
                let reason = code == -1743
                    ? "Messages Automation access isn't granted — allow it in System Settings › Privacy & Security › Automation"
                    : shortCode ? noTextRelay
                    : (err[NSAppleScript.errorMessage] as? String ?? "Messages refused the send")
                post(actionId: actionId, ok: false, error: reason, extra: refusal(code))
                return
            }
            if out?.stringValue == noSMSAccount {
                // The script stopped before any send: this Mac has no SMS account.
                post(actionId: actionId, ok: true, error: "", extra: ["delivery": noSMSAccount])
                return
            }
            // Messages accepting a text is not the text going out. Its own
            // store says which, so read the row back before answering.
            let seen = MessageDeliveryCheck.settle(to: to, text: text, sinceNs: since)
            post(actionId: actionId, ok: true, error: "",
                 extra: ["delivery": seen.state.rawValue, "delivery_service": seen.service,
                         "delivery_error": seen.error])
        }
    }

    // Runs a Mail/Messages script and reports the outcome, so the six actions
    // below don't each repeat the NSAppleScript + TCC-code + post dance.
    private static func run(actionId: String, app: String, script: String,
                            parse: ((String) -> [String: Any])? = nil) {
        var err: NSDictionary?
        guard let s = NSAppleScript(source: script) else {
            post(actionId: actionId, ok: false, error: "couldn't build the \(app) script")
            return
        }
        let out = s.executeAndReturnError(&err)
        if let err {
            let code = err[NSAppleScript.errorNumber] as? Int ?? 0
            let reason = code == -1743
                ? "\(app) Automation access isn't granted — allow it in System Settings › Privacy & Security › Automation"
                : (err[NSAppleScript.errorMessage] as? String ?? "\(app) refused the request")
            post(actionId: actionId, ok: false, error: reason, extra: refusal(code))
            return
        }
        // A script may hand back what it actually acted on. That is the
        // difference between "something succeeded" and a receipt.
        post(actionId: actionId, ok: true, error: "",
             extra: parse?(out.stringValue ?? "") ?? [:])
    }

    static func prepareEmailReply(actionId: String, messageId: String, body: String,
                                  replyAll: Bool, account: String, accountID: String = "") {
        runReply(actionId: actionId, messageId: messageId, body: body,
                 replyAll: replyAll, account: account, expected: nil, sourceAccountID: accountID)
    }

    static func replyToEmail(actionId: String, messageId: String, body: String,
                             replyAll: Bool, account: String = "",
                             expected: [String: Any] = [:]) {
        guard !expected.isEmpty else {
            post(actionId: actionId, ok: false, error: "Missing approved reply envelope; nothing sent.")
            return
        }
        runReply(actionId: actionId, messageId: messageId, body: body,
                 replyAll: replyAll, account: account, expected: expected)
    }

    private static func runReply(actionId: String, messageId: String, body: String,
                                 replyAll: Bool, account: String, expected: [String: Any]?,
                                 sourceAccountID: String = "") {
        DispatchQueue.global(qos: .userInitiated).async {
            guard let source = MailReplyScript.build(messageID: messageId, account: account,
                                                     body: body, replyAll: replyAll, expected: expected,
                                                     sourceAccountID: sourceAccountID),
                  let script = NSAppleScript(source: source) else {
                post(actionId: actionId, ok: false, error: "Invalid reply contract; nothing sent.")
                return
            }
            var error: NSDictionary?
            let result = script.executeAndReturnError(&error)
            if let error {
                let code = error[NSAppleScript.errorNumber] as? Int ?? 0
                post(actionId: actionId, ok: false,
                     error: error[NSAppleScript.errorMessage] as? String ?? "Mail could not verify the reply.",
                     extra: refusal(code))
                return
            }
            guard let envelope = MailReplyScript.decode(result) else {
                post(actionId: actionId, ok: false,
                     error: "Reply outcome unknown: Mail returned no readable envelope. Do not retry automatically.")
                return
            }
            post(actionId: actionId, ok: true, error: "",
                 extra: ["reply": envelope, "accepted": expected != nil])
        }
    }

    static func draftEmail(actionId: String, to: [String], cc: [String],
                           subject: String, body: String) {
        DispatchQueue.global(qos: .userInitiated).async {
            var recipientLines = to.map {
                "make new to recipient at end of to recipients with properties {address:\"\(escape($0))\"}"
            }
            recipientLines += cc.map {
                "make new cc recipient at end of cc recipients with properties {address:\"\(escape($0))\"}"
            }
            // visible:true and NO `send` — the entire difference from
            // sendEmail. The window is brought to the front so the user
            // actually sees the thing they asked to review.
            let script = """
            tell application "Mail"
                set newMsg to make new outgoing message with properties {subject:"\(escape(subject))", content:"\(escape(body))", visible:true}
                tell newMsg
                    \(recipientLines.joined(separator: "\n            "))
                end tell
                activate
            end tell
            """
            run(actionId: actionId, app: "Mail", script: script)
        }
    }

    static func draftMessage(actionId: String, to: String, text: String) {
        DispatchQueue.global(qos: .userInitiated).async {
            // Messages exposes no "create draft" verb, so this opens the
            // conversation and pastes the text into the compose field without
            // pressing send. System Events needs Accessibility, which is a
            // different grant from Automation — reported as such if missing.
            // FAILS CLOSED. The previous version wrapped the chat lookup in a
            // bare `try … end try` and then typed REGARDLESS of whether it had
            // found anything — so when the lookup missed, `keystroke` went to
            // whatever conversation happened to be selected in Messages.
            // Verified 2026-08-10 from a user report: asked to draft their
            // mother an update, Harbor typed the whole message into an
            // unrelated group chat she is not even a member of, and still
            // reported `ok: true` — the tool then told the user "Messages
            // opened with a draft to 1 (555) 555-0142", naming a recipient it
            // had never targeted.
            //
            // So the selection is VERIFIED before anything is put in place:
            // only an exact one-to-one chat id counts (oneToOneChatIDs), and
            // the script returns NOTFOUND otherwise. The text is pasted, never
            // typed: a typed line feed is a Return, and Return sends. Messages
            // must still be in front at the moment of the paste, or the keys
            // would land in whatever app is.
            let chatIDs = MessageDeliveryCheck.oneToOneChatIDs(to)
            let notFound = "no existing Messages conversation matches \(to) — "
                + "nothing was typed. Open or start that conversation "
                + "once, or send it directly instead of drafting."
            guard !chatIDs.isEmpty else {
                post(actionId: actionId, ok: false, error: notFound)
                return
            }
            let candidates = "{" + chatIDs.map { "\"\(escape($0))\"" }.joined(separator: ", ") + "}"
            let select = """
            tell application "Messages"
                activate
                set didTarget to false
                repeat with chatID in \(candidates)
                    if didTarget is false then
                        try
                            set wantedID to contents of chatID
                            set hits to (every chat whose id is wantedID)
                            if (count of hits) is 1 then
                                set selected of (item 1 of hits) to true
                                set didTarget to true
                            end if
                        end try
                    end if
                end repeat
                if didTarget is false then return "NOTFOUND"
            end tell
            return "OK"
            """
            // The paste is read by Messages when it handles Cmd-V, so the
            // borrowed clipboard is kept a moment after the keystroke.
            let paste = """
            delay 0.4
            tell application "System Events"
                if frontmost of process "Messages" is false then return "NOTFRONT"
                keystroke "v" using command down
            end tell
            delay 0.5
            return "OK"
            """
            func execute(_ source: String) -> String? {
                guard let s = NSAppleScript(source: source) else {
                    post(actionId: actionId, ok: false, error: "couldn't build the Messages script")
                    return nil
                }
                var err: NSDictionary?
                let out = s.executeAndReturnError(&err)
                if let err {
                    let code = err[NSAppleScript.errorNumber] as? Int ?? 0
                    let reason: String
                    switch code {
                    case -1743:
                        reason = "Messages Automation access isn't granted — allow it in System Settings › Privacy & Security › Automation"
                    case -25211, -1719:
                        reason = "typing the draft needs \(PrivacyNames.accessibility) access — allow Harbor in \(PrivacyNames.accessibilityPath)"
                    default:
                        reason = err[NSAppleScript.errorMessage] as? String ?? "Messages refused the draft"
                    }
                    post(actionId: actionId, ok: false, error: reason)
                    return nil
                }
                return out.stringValue ?? ""
            }
            guard let selected = execute(select) else { return }
            // The script ran cleanly but found no conversation, so it typed
            // NOTHING. Reported as a failure rather than swallowed: the whole
            // point is that the caller must not go on to tell the user a draft
            // is waiting for someone it never reached.
            if selected == "NOTFOUND" {
                post(actionId: actionId, ok: false, error: notFound)
                return
            }
            let restore = borrowPasteboard(for: text)
            let pasted = execute(paste)
            restore()
            guard let pasted else { return }
            if pasted == "NOTFRONT" {
                post(actionId: actionId, ok: false,
                     error: "Messages wasn't in front when the draft was ready, so nothing was typed. "
                          + "Try again, or send it directly instead of drafting.")
                return
            }
            post(actionId: actionId, ok: true, error: "")
        }
    }

    /// Puts `text` on the general pasteboard for a draft's paste and returns
    /// what puts the previous contents back, unless something else has
    /// written to the pasteboard in the meantime.
    private static func borrowPasteboard(for text: String) -> () -> Void {
        var restore: () -> Void = {}
        DispatchQueue.main.sync {
            let pb = NSPasteboard.general
            let saved: [NSPasteboardItem] = (pb.pasteboardItems ?? []).map { item in
                let copy = NSPasteboardItem()
                for type in item.types {
                    if let data = item.data(forType: type) { copy.setData(data, forType: type) }
                }
                return copy
            }
            pb.clearContents()
            pb.setString(text, forType: .string)
            // Clipboard managers skip transient entries, so the draft stays out of their history.
            pb.setData(Data(), forType: NSPasteboard.PasteboardType("org.nspasteboard.TransientType"))
            let ours = pb.changeCount
            restore = {
                DispatchQueue.main.sync {
                    guard pb.changeCount == ours else { return }
                    pb.clearContents()
                    if !saved.isEmpty { pb.writeObjects(saved) }
                }
            }
        }
        return restore
    }

    static func markEmailRead(actionId: String, messageId: String, account: String = "", read: Bool) {
        DispatchQueue.global(qos: .userInitiated).async {
            let script = """
            tell application "Mail"
            \(MailActionScript.findInboxMessage(messageID: messageId, account: account))
                set read status of theMsg to \(read ? "true" : "false")
            end tell
            """
            run(actionId: actionId, app: "Mail", script: script)
        }
    }

    static func archiveEmail(actionId: String, messageId: String, account: String = "") {
        DispatchQueue.global(qos: .userInitiated).async {
            // Prefer the account's real Archive mailbox; fall back to a
            // top-level one. Deliberately a MOVE, never `delete` — the tool
            // promises the message stays findable.
            let script = """
            tell application "Mail"
            \(MailActionScript.findInboxMessage(messageID: messageId, account: account))
                set acct to account of mailbox of theMsg
                set archiveBox to missing value
                try
                    set archiveBox to mailbox "Archive" of acct
                end try
                if archiveBox is missing value then
                    try
                        set archiveBox to mailbox "Archive"
                    end try
                end if
                if archiveBox is missing value then error "no Archive mailbox found for this account"
                move theMsg to archiveBox
            end tell
            """
            run(actionId: actionId, app: "Mail", script: script)
        }
    }

    static func forwardEmail(actionId: String, messageId: String, to: [String], body: String) {
        guard !to.isEmpty else {
            post(actionId: actionId, ok: false, error: "forwardEmail needs at least one recipient")
            return
        }
        DispatchQueue.global(qos: .userInitiated).async {
            // MailActionScript.forwardEmail checks the forward (original kept,
            // note above it, recipients, sending address) before `send`, and
            // returns its receipt only after Mail answers true to `send`.
            let source = MailActionScript.forwardEmail(messageID: messageId, to: to, note: body)
            guard let script = NSAppleScript(source: source) else {
                post(actionId: actionId, ok: false, error: "couldn't build the Mail script")
                return
            }
            var err: NSDictionary?
            let out = script.executeAndReturnError(&err)
            if let err {
                let code = err[NSAppleScript.errorNumber] as? Int ?? 0
                let reason = code == -1743
                    ? "Mail Automation access isn't granted — allow it in System Settings › Privacy & Security › Automation"
                    : (err[NSAppleScript.errorMessage] as? String ?? "Mail refused the forward")
                // A stop at one of the script's own checks before `send` is
                // proof nothing went out, like the automation refusal.
                let checked = MailActionScript.preSendCheck(
                    code: code, message: err[NSAppleScript.errorMessage] as? String ?? "")
                post(actionId: actionId, ok: false, error: reason,
                     extra: refusal(code).merging(checked) { current, _ in current })
                return
            }
            guard let receipt = MailActionScript.decodeForward(out) else {
                post(actionId: actionId, ok: false,
                     error: "Forward outcome unknown: Mail returned no readable receipt. Do not retry automatically.")
                return
            }
            post(actionId: actionId, ok: true, error: "", extra: ["forward": receipt])
        }
    }

    static func flagEmail(actionId: String, messageId: String, account: String = "", flagged: Bool) {
        DispatchQueue.global(qos: .userInitiated).async {
            let script = """
            tell application "Mail"
            \(MailActionScript.findInboxMessage(messageID: messageId, account: account))
                set flagged status of theMsg to \(flagged ? "true" : "false")
            end tell
            """
            run(actionId: actionId, app: "Mail", script: script)
        }
    }

    private static func post(actionId: String, ok: Bool, error: String,
                             extra: [String: Any] = [:]) {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/action_result")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var payload: [String: Any] = [
            "action_id": actionId, "ok": ok, "error": error,
        ]
        payload.merge(extra) { current, _ in current }
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        req.timeoutInterval = 10
        // Checked and retried (swarm #32): a lost post left the service waiting 45 s and
        // calling a send that went out unconfirmed. Keyed by action_id, so a repeat is safe.
        Task.detached(priority: .userInitiated) {
            let delivered = await ResultPost.deliver {
                let (_, response) = try await URLSession.shared.data(for: req)
                return (response as? HTTPURLResponse)?.statusCode ?? 0
            }
            if !delivered { NSLog("%@", "Harbor outbound: the result for an action couldn't be posted") }
        }
    }
}

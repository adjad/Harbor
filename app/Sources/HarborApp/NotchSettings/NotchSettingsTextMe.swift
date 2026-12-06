import SwiftUI

/// Settings ▸ Brief ▸ Text me (service/text_me.py): Harbor texts the person's own phone, through
/// Messages on this Mac, for the few things they choose. Off until they turn it on and save the
/// number or iMessage address texts go to. The rows show only what the service confirmed.
struct NotchSettingsTextMe: View {
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    @State private var state: HarborClient.TextMeState?
    @State private var handleDraft = ""
    @State private var saving = false
    @State private var checking = false
    /// The switch was turned on before a number was saved: it stays on here and the next
    /// Save (or Return) turns Text me on with that number (TextMeFlow).
    @State private var waitingForNumber = false
    @State private var message: String?
    @State private var messageIsError = false
    /// The test text Send test is waiting on, by the key the service gave it.
    @State private var followedTest: String?

    static let mainHelp = "Harbor sends a short text to your own phone through Messages on this Mac, "
        + "so a reminder reaches you away from the Mac. Only to the number you save here, never anyone else."
    static let handleHelp = "Your own phone number or iMessage address. Texting your own Apple ID may not "
        + "ring your phone; use Send a test text to check."
    static let kinds: [(key: String, title: String, line: String)] = [
        ("reminders", "Reminders", "Your reminders, when they're due"),
        ("deadlines", "Exams and assignments", "Three hours before they're due"),
        ("events", "Meetings and events", "Shortly before they start"),
        ("urgent", "Urgent mail and texts", "A fraud check, a new sign-in, a travel change"),
    ]

    var body: some View {
        Group {
            if let shown = state {
                rows(shown)
            } else {
                NotchSettingsRow("Text me", help: Self.mainHelp) {
                    Text(checking ? "Checking…" : "Not confirmed · check again")
                } control: {
                    NotchSettingsChrome.pill("Check") { Task { await refresh() } }
                        .disabled(checking)
                }
                note
            }
        }
        .task {
            guard refreshes else { return }
            await refresh()
        }
    }

    @ViewBuilder private var note: some View {
        if let message {
            NotchSettingsChrome.note(message, tone: messageIsError ? .bad : .plain)
        }
    }

    @ViewBuilder private func rows(_ shown: HarborClient.TextMeState) -> some View {
        NotchSettingsRow("Text me", help: Self.mainHelp, detailLines: nil) {
            Text(shown.enabled ? "Texts go to \(shown.handle)" : "Get a text on your phone for what you choose below")
        } control: {
            Toggle("Text me", isOn: Binding(
                get: { TextMeFlow.switchOn(enabled: shown.enabled, waitingForNumber: waitingForNumber) },
                set: { on in
                    if !on && !shown.enabled {
                        // Only waiting here: nothing was written, so nothing to undo.
                        waitingForNumber = false
                        message = nil
                        return
                    }
                    apply(TextMeFlow.toggle(on: on, draft: handleDraft, saved: shown.handle))
                }))
            .toggleStyle(NotchSwitch())
            .disabled(saving)
        }
        NotchSettingsChrome.hairline
        NotchSettingsRow("Send texts to", help: Self.handleHelp, detailLines: nil) {
            Text(TextMeFlow.handleLine(saved: shown.handle, suggested: shown.suggestedHandle))
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.field("Your phone number", text: $handleDraft,
                                          label: "Phone number or iMessage address for texts", width: 180)
                    .onSubmit { submit(shown) }
                    .disabled(saving)
                if TextMeFlow.showsSave(draft: handleDraft, saved: shown.handle, waitingForNumber: waitingForNumber) {
                    NotchSettingsChrome.pill(TextMeFlow.saveTitle(waitingForNumber: waitingForNumber), primary: true) {
                        submit(shown)
                    }
                    .disabled(saving)
                } else if shown.handle.isEmpty, !shown.suggestedHandle.isEmpty {
                    NotchSettingsChrome.pill("Use this") { handleDraft = shown.suggestedHandle }
                        .accessibilityLabel("Use \(shown.suggestedHandle) for texts")
                }
            }
        }
        // A refusal or the ask for a number sits under the number it is about.
        note
        if shown.enabled {
            ForEach(Self.kinds, id: \.key) { kind in
                NotchSettingsChrome.hairline
                NotchSettingsRow(kind.title, help: kind.line) {
                    Text(kind.line)
                } control: {
                    Toggle("Text me about \(kind.title.lowercased())",
                           isOn: Binding(get: { shown.kinds[kind.key] ?? false }, set: { on in
                               save(enabled: true, handle: shown.handle, kinds: [kind.key: on])
                           }))
                    .toggleStyle(NotchSwitch())
                    .disabled(saving)
                }
            }
            NotchSettingsChrome.hairline
            NotchSettingsRow("Send a test text", help: "Sends one text to \(shown.handle) within a minute.",
                             detailLines: nil) {
                Text(TextMeFlow.countLine(sentToday: shown.sentToday, dailyCap: shown.dailyCap))
            } control: {
                NotchSettingsChrome.pill("Send test") { sendTest() }
                    .disabled(saving)
            }
        }
    }

    private func submit(_ shown: HarborClient.TextMeState) {
        apply(TextMeFlow.submit(draft: handleDraft, saved: shown.handle, enabled: shown.enabled,
                                waitingForNumber: waitingForNumber))
    }

    private func apply(_ step: TextMeFlow.Step) {
        switch step {
        case .none:
            return
        case .askForNumber:
            waitingForNumber = true
            message = TextMeFlow.askForNumberLine
            messageIsError = false
        case let .save(enabled, handle):
            save(enabled: enabled, handle: handle, kinds: nil)
        }
    }

    private func refresh() async {
        checking = true
        let confirmed = await HarborClient().textMeState()
        checking = false
        guard !saving else { return }
        state = confirmed
        if let confirmed {
            waitingForNumber = TextMeFlow.waitingAfterRead(waiting: waitingForNumber, serviceEnabled: confirmed.enabled)
        }
        if let confirmed, handleDraft.isEmpty { handleDraft = confirmed.handle }
        let line = TextMeFlow.lineAfterCheck(message, readOK: confirmed != nil)
        if line != message {
            message = line
            messageIsError = false
        }
    }

    /// One change at a time; the rows show what the service confirmed. A refusal keeps the
    /// switch where the person put it and says why, under the number.
    private func save(enabled: Bool, handle: String, kinds: [String: Bool]?) {
        guard !saving else { return }
        saving = true
        message = nil
        Task {
            let reply = await HarborClient().setTextMe(enabled: enabled, handle: handle, kinds: kinds)
            switch reply {
            case .confirmed(let confirmed):
                confirm(confirmed, kinds: kinds)
            case .refused(let reason):
                message = reason
                messageIsError = true
                // A refused turn-on leaves Text me off: keep the switch on, waiting for a
                // corrected number, so the next Save turns it on.
                waitingForNumber = TextMeFlow.waitingAfterRefusal(
                    waiting: waitingForNumber, askedOn: enabled, kindChange: kinds != nil,
                    serviceEnabled: state?.enabled ?? false)
            case .lost:
                // A lost reply may mean the write happened; only a fresh read can tell, by
                // comparing what it shows with what was asked for.
                let reread = await HarborClient().textMeState()
                let outcome = TextMeFlow.afterLostReply(enabled: enabled, handle: handle, kinds: kinds,
                                                        reread: reread.map { ($0.enabled, $0.handle, $0.kinds) })
                switch outcome {
                case .saved:
                    if let reread { confirm(reread, kinds: kinds) }
                case .unchanged:
                    // The read got through and shows the old setting: say it didn't save.
                    state = reread
                    message = TextMeFlow.lostReplyLine(outcome)
                    messageIsError = true
                case .unconfirmed:
                    // Neither reply nor read: the rows give way to Check, which reads again.
                    state = nil
                    message = TextMeFlow.lostReplyLine(outcome)
                    messageIsError = true
                }
            }
            saving = false
        }
    }

    /// The service confirmed a write. A number or switch change (not a kind) says where
    /// texts now go, in the stored form, so a half-typed number stands out.
    private func confirm(_ confirmed: HarborClient.TextMeState, kinds: [String: Bool]?) {
        state = confirmed
        handleDraft = confirmed.handle
        // A confirmed reply never needs the wait: a waiting save sends on, an off-toggle ends it.
        waitingForNumber = false
        if kinds == nil, confirmed.enabled {
            message = TextMeFlow.savedLine(handle: confirmed.handle)
            messageIsError = false
        }
    }

    private func sendTest() {
        guard !saving else { return }
        saving = true
        Task {
            let key = await HarborClient().sendTextMeTest()
            message = key == nil ? TextMeFlow.testRefusedLine : TextMeFlow.testQueuedLine
            messageIsError = key == nil
            followedTest = key
            saving = false
            if let key, !key.isEmpty { await followTest(key) }
        }
    }

    /// The gates run when the test goes, not when it is queued: read the service for up to 90
    /// seconds and replace "on its way" with what became of this test (sent, or why not).
    private func followTest(_ key: String) async {
        for _ in 0..<18 {
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            // A newer test, a save or a refusal is on the card now: leave it.
            guard followedTest == key, message == TextMeFlow.testQueuedLine else { return }
            guard let read = await HarborClient().textMeState(), let test = read.lastTest, test.key == key,
                  let outcome = TextMeFlow.testOutcome(state: test.state, reason: test.reason) else { continue }
            guard followedTest == key, message == TextMeFlow.testQueuedLine else { return }
            if !saving { state = read }
            message = outcome.line
            messageIsError = outcome.isError
            return
        }
        if followedTest == key, message == TextMeFlow.testQueuedLine {
            message = TextMeFlow.testWaitingLine
            messageIsError = false
        }
    }
}

extension HarborClient {
    /// What the Text me rows show, as the service confirmed it.
    struct TextMeState: Equatable {
        let enabled: Bool
        let handle: String
        let kinds: [String: Bool]
        let suggestedHandle: String
        let sentToday: Int
        let dailyCap: Int
        /// The newest test text and what became of it (service/text_me.py status()).
        var lastTest: TextMeTest? = nil
    }

    struct TextMeTest: Equatable {
        let key: String
        let state: String
        let reason: String
    }

    enum TextMeReply: Equatable {
        case confirmed(TextMeState)
        case refused(String)
        case lost
    }

    /// GET /assistant/text-me, or nil when it can't be read.
    func textMeState() async -> TextMeState? {
        let url = Self.baseURL.appendingPathComponent("assistant/text-me")
        guard let (data, response) = try? await URLSession.shared.data(from: url),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return Self.textMeState(data)
    }

    /// PUT /assistant/text-me. A 422 carries the reason in words (a bad number, no number).
    func setTextMe(enabled: Bool, handle: String, kinds: [String: Bool]?) async -> TextMeReply {
        var req = URLRequest(url: Self.baseURL.appendingPathComponent("assistant/text-me"))
        req.httpMethod = "PUT"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var body: [String: Any] = ["enabled": enabled, "handle": handle]
        if let kinds { body["kinds"] = kinds }
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              let status = (response as? HTTPURLResponse)?.statusCode else { return .lost }
        if status == 200, let state = Self.textMeState(data) { return .confirmed(state) }
        if status == 422 {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"]
            return .refused(TextMeFlow.refusal(detail: detail))
        }
        return .lost
    }

    /// POST /assistant/text-me/test: the queued test's key ("" from a service that gives none),
    /// or nil when nothing was queued.
    func sendTextMeTest() async -> String? {
        var req = URLRequest(url: Self.baseURL.appendingPathComponent("assistant/text-me/test"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["key"] as? String ?? ""
    }

    static func textMeState(_ data: Data) -> TextMeState? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let flag = obj["enabled"] as? NSNumber, CFGetTypeID(flag) == CFBooleanGetTypeID() else { return nil }
        var kinds: [String: Bool] = [:]
        for (key, value) in (obj["kinds"] as? [String: Any]) ?? [:] {
            if let number = value as? NSNumber, CFGetTypeID(number) == CFBooleanGetTypeID() {
                kinds[key] = number.boolValue
            }
        }
        func count(_ name: String) -> Int {
            guard let number = obj[name] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() else { return 0 }
            return max(0, number.intValue)
        }
        var lastTest: TextMeTest?
        if let test = obj["last_test"] as? [String: Any], let key = test["key"] as? String,
           let state = test["state"] as? String {
            lastTest = TextMeTest(key: key, state: state, reason: test["reason"] as? String ?? "")
        }
        return TextMeState(enabled: flag.boolValue, handle: obj["handle"] as? String ?? "", kinds: kinds,
                           suggestedHandle: obj["suggested_handle"] as? String ?? "",
                           sentToday: count("sent_today"), dailyCap: count("daily_cap"), lastTest: lastTest)
    }
}

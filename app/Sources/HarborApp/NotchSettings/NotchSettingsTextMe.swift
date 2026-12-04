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
    @State private var message: String?
    @State private var messageIsError = false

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
            }
            if let message {
                NotchSettingsChrome.note(message, tone: messageIsError ? .bad : .plain)
            }
        }
        .task {
            guard refreshes else { return }
            await refresh()
        }
    }

    @ViewBuilder private func rows(_ shown: HarborClient.TextMeState) -> some View {
        NotchSettingsRow("Text me", help: Self.mainHelp, detailLines: nil) {
            Text(shown.enabled ? "Texts go to \(shown.handle)" : "Get a text on your phone for what you choose below")
        } control: {
            Toggle("Text me", isOn: Binding(get: { shown.enabled }, set: { on in
                save(enabled: on, handle: on ? draftOrSaved(shown) : shown.handle, kinds: nil)
            }))
            .toggleStyle(NotchSwitch())
            .disabled(saving)
        }
        NotchSettingsChrome.hairline
        NotchSettingsRow("Send texts to", help: Self.handleHelp, detailLines: nil) {
            Text(shown.handle.isEmpty ? "Your phone number or iMessage address" : shown.handle)
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.field(shown.suggestedHandle.isEmpty ? "+1 555 010 0199" : shown.suggestedHandle,
                                          text: $handleDraft, label: "Phone number or iMessage address for texts",
                                          width: 180)
                    .disabled(saving)
                if !handleDraft.trimmingCharacters(in: .whitespaces).isEmpty, handleDraft != shown.handle {
                    NotchSettingsChrome.pill("Save", primary: true) {
                        save(enabled: shown.enabled, handle: handleDraft, kinds: nil)
                    }
                    .disabled(saving)
                } else if shown.handle.isEmpty, !shown.suggestedHandle.isEmpty {
                    NotchSettingsChrome.pill("Use this") { handleDraft = shown.suggestedHandle }
                        .accessibilityLabel("Use \(shown.suggestedHandle) for texts")
                }
            }
        }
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
                Text("\(shown.sentToday) of \(shown.dailyCap) texts sent in the last day")
            } control: {
                NotchSettingsChrome.pill("Send test") { sendTest() }
                    .disabled(saving)
            }
        }
    }

    private func draftOrSaved(_ shown: HarborClient.TextMeState) -> String {
        let draft = handleDraft.trimmingCharacters(in: .whitespaces)
        return draft.isEmpty ? shown.handle : draft
    }

    private func refresh() async {
        checking = true
        let confirmed = await HarborClient().textMeState()
        checking = false
        guard !saving else { return }
        state = confirmed
        if let confirmed, handleDraft.isEmpty { handleDraft = confirmed.handle }
    }

    /// One change at a time; the rows show what the service confirmed.
    private func save(enabled: Bool, handle: String, kinds: [String: Bool]?) {
        guard !saving else { return }
        saving = true
        message = nil
        Task {
            let reply = await HarborClient().setTextMe(enabled: enabled, handle: handle, kinds: kinds)
            switch reply {
            case .confirmed(let confirmed):
                state = confirmed
                handleDraft = confirmed.handle
            case .refused(let reason):
                message = reason
                messageIsError = true
            case .lost:
                // A lost reply may mean the write happened; only a fresh read can tell.
                state = await HarborClient().textMeState()
            }
            saving = false
        }
    }

    private func sendTest() {
        guard !saving else { return }
        saving = true
        Task {
            let queued = await HarborClient().sendTextMeTest()
            message = queued ? "Test text on its way. Check your phone in a minute."
                             : "Couldn't queue a test text. Is Text me on with a number saved?"
            messageIsError = !queued
            saving = false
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
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            return .refused(detail ?? "That number or address doesn't look right.")
        }
        return .lost
    }

    /// POST /assistant/text-me/test: true when a test text was queued.
    func sendTextMeTest() async -> Bool {
        var req = URLRequest(url: Self.baseURL.appendingPathComponent("assistant/text-me/test"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("{}".utf8)
        guard let (_, response) = try? await URLSession.shared.data(for: req) else { return false }
        return (response as? HTTPURLResponse)?.statusCode == 200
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
        return TextMeState(enabled: flag.boolValue, handle: obj["handle"] as? String ?? "", kinds: kinds,
                           suggestedHandle: obj["suggested_handle"] as? String ?? "",
                           sentToday: count("sent_today"), dailyCap: count("daily_cap"))
    }
}

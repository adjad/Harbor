import Foundation

/// "People can ask Harbor" (service/delegate): the card's state, from GET /delegate, and
/// the owner's answers. Names and notes in here come from other people: they are shown
/// as plain text and never acted on.
struct DelegateKind: Identifiable, Equatable {
    var id: String
    var label: String
    var on: Bool
    var acts: Bool
}

struct DelegatePlatform: Identifiable, Equatable {
    var id: String
    var label: String
    var enabled: Bool
    var inChannel: Bool
}

struct DelegatePerson: Identifiable, Equatable {
    var id: String          // the service's key: app, workspace and the person's user id
    var app: String
    var askerID: String
    var whereLabel: String  // "workspace “…” (T1)", "server 123" or "direct messages"
    var name: String
    var status: String      // approved | blocked | once
    var autoAccept: Bool
}

struct DelegateAsk: Identifiable, Equatable {
    var id: String
    var app: String
    var name: String
    var askerID: String
    var whereLabel: String
    var kind: String
    var when: String
}

struct DelegateMeetingRequest: Identifiable, Equatable {
    var id: String
    var app: String
    var name: String
    var askerID: String
    var whereLabel: String
    var move: Bool
    var when: String
    var minutes: Int
}

struct DelegateNote: Identifiable, Equatable {
    var id: String
    var app: String
    var name: String
    var askerID: String
    var whereLabel: String
    var text: String
    var when: String
}

struct DelegateLogLine: Identifiable, Equatable {
    var id: Int
    var when: String
    var app: String
    var name: String
    var askerID: String
    var kind: String
    var outcome: String
    var shared: String
    var reason: String
    var note: String
}

struct DelegateState: Equatable {
    var enabled = false
    var ownerName = ""
    var horizonDays = 14
    var modelFallback = false
    var awayToday = false
    var platforms: [DelegatePlatform] = []
    var kinds: [DelegateKind] = []
    var sharingText = ""
    var people: [DelegatePerson] = []
    var asks: [DelegateAsk] = []
    var requests: [DelegateMeetingRequest] = []
    var notes: [DelegateNote] = []
    var log: [DelegateLogLine] = []
    /// Set when the service's saved list is damaged: the bot answers nobody until Start over.
    var stateProblem = ""

    var meetingsOn: Bool { kinds.first(where: { $0.id == "request_meeting" })?.on ?? false }
}

enum DelegateParse {
    static func state(_ json: Any?) -> DelegateState? {
        guard let root = json as? [String: Any], let enabled = root["enabled"] as? Bool else { return nil }
        var s = DelegateState()
        s.enabled = enabled
        s.ownerName = root["owner_name"] as? String ?? ""
        s.horizonDays = root["horizon_days"] as? Int ?? 14
        s.modelFallback = root["model_fallback"] as? Bool ?? false
        s.awayToday = root["away_today"] as? Bool ?? false
        s.sharingText = root["sharing_text"] as? String ?? ""
        s.stateProblem = root["state_problem"] as? String ?? ""
        s.platforms = (root["platforms"] as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row["id"] as? String else { return nil }
            return DelegatePlatform(id: id, label: row["label"] as? String ?? id,
                                    enabled: row["enabled"] as? Bool ?? false,
                                    inChannel: row["in_channel"] as? Bool ?? false)
        }
        s.kinds = (root["kinds"] as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row["id"] as? String else { return nil }
            return DelegateKind(id: id, label: row["label"] as? String ?? id, on: row["on"] as? Bool ?? false,
                                acts: row["acts"] as? Bool ?? false)
        }
        s.people = (root["people"] as? [[String: Any]] ?? []).compactMap { row in
            guard let key = row["key"] as? String else { return nil }
            return DelegatePerson(id: key, app: row["app"] as? String ?? "", askerID: row["asker_id"] as? String ?? "",
                                  whereLabel: row["where"] as? String ?? "", name: row["name"] as? String ?? "", status: row["status"] as? String ?? "",
                                  autoAccept: row["auto_accept"] as? Bool ?? false)
        }
        s.asks = (root["asks"] as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row["id"] as? String else { return nil }
            return DelegateAsk(id: id, app: row["app"] as? String ?? "", name: row["name"] as? String ?? "",
                               askerID: row["asker_id"] as? String ?? "",
                               whereLabel: row["where"] as? String ?? "", kind: row["kind"] as? String ?? "",
                               when: row["when"] as? String ?? "")
        }
        s.requests = (root["requests"] as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row["id"] as? String else { return nil }
            return DelegateMeetingRequest(id: id, app: row["app"] as? String ?? "", name: row["name"] as? String ?? "",
                                   askerID: row["asker_id"] as? String ?? "",
                                   whereLabel: row["where"] as? String ?? "", move: row["move"] as? Bool ?? false,
                                   when: row["when"] as? String ?? "", minutes: row["minutes"] as? Int ?? 0)
        }
        s.notes = (root["notes"] as? [[String: Any]] ?? []).compactMap { row in
            guard let id = row["id"] as? String else { return nil }
            return DelegateNote(id: id, app: row["app"] as? String ?? "", name: row["name"] as? String ?? "",
                                askerID: row["asker_id"] as? String ?? "",
                                whereLabel: row["where"] as? String ?? "", text: row["text"] as? String ?? "", when: row["when"] as? String ?? "")
        }
        s.log = (root["log"] as? [[String: Any]] ?? []).enumerated().map { index, row in
            DelegateLogLine(id: index, when: row["when"] as? String ?? "", app: row["app"] as? String ?? "",
                            name: row["name"] as? String ?? "", askerID: row["asker_id"] as? String ?? "",
                            kind: row["kind"] as? String ?? "", outcome: row["outcome"] as? String ?? "",
                            shared: row["shared"] as? String ?? "", reason: row["reason"] as? String ?? "",
                            note: row["note"] as? String ?? "")
        }
        return s
    }

    /// Who someone is, for the owner: fixed words first, then the stable user id and where,
    /// then the display name in quotes (it is whatever they typed, never their identity).
    static func who(_ app: String, _ askerID: String, _ whereLabel: String, _ name: String) -> String {
        var line = "\(app) user \(askerID)"
        if !whereLabel.isEmpty { line += " in \(whereLabel)" }
        let shown = name.trimmingCharacters(in: .whitespaces)
        if !shown.isEmpty { line += ", shown as “\(shown)”" }
        return line
    }
}

@MainActor
final class DelegateModel: ObservableObject {
    static let shared = DelegateModel()

    @Published var state = DelegateState()
    @Published var loaded = false
    @Published var problem: String?
    /// The last plain sentence from a change (the service's refusal, say).
    @Published var note: String?
    @Published var busy = false

    let live: Bool

    init(live: Bool = true) { self.live = live }

    /// The render fixtures' state, all of it invented; never contacts the service.
    static func sample(known: Bool) -> DelegateModel {
        let model = DelegateModel(live: false)
        var s = DelegateState()
        s.sharingText = "Free or busy only. Harbor says when you're free or busy, and never what an event is, "
            + "who is in it or where it is."
        s.platforms = [DelegatePlatform(id: "slack", label: "Slack", enabled: known, inChannel: false),
                       DelegatePlatform(id: "discord", label: "Discord", enabled: false, inChannel: false)]
        s.kinds = [
            DelegateKind(id: "free_now", label: "Is free right now", on: true, acts: false),
            DelegateKind(id: "free_windows", label: "Free times today or on a day", on: true, acts: false),
            DelegateKind(id: "leave_note", label: "Leave you a note", on: true, acts: false),
            DelegateKind(id: "request_meeting", label: "Ask for a meeting (you approve each one unless you let that person book without asking)", on: known, acts: true),
        ]
        if known {
            s.enabled = true
            s.ownerName = "Sam"
            s.people = [DelegatePerson(id: "slack|T1|U100", app: "Slack", askerID: "U100",
                                       whereLabel: "workspace “Example Team” (T1)", name: "Robin Example",
                                       status: "approved", autoAccept: false)]
            s.asks = [DelegateAsk(id: "a1", app: "Slack", name: "Jo Sample", askerID: "U200",
                                  whereLabel: "workspace “Example Team” (T1)",
                                  kind: "Free times today or on a day", when: "Wed Dec 9, 10:02 AM")]
            s.requests = [DelegateMeetingRequest(id: "r1", app: "Slack", name: "Robin Example", askerID: "U100",
                                          whereLabel: "workspace “Example Team” (T1)",
                                          move: false, when: "Thu Dec 10, 12:00 PM", minutes: 30)]
            s.notes = [DelegateNote(id: "n1", app: "Slack", name: "Robin Example", askerID: "U100",
                                    whereLabel: "workspace “Example Team” (T1)", text: "Running a few minutes late.",
                                    when: "Wed Dec 9, 9:40 AM")]
            s.log = [DelegateLogLine(id: 0, when: "Wed Dec 9, 10:01 AM", app: "Slack", name: "Robin Example",
                                     askerID: "U100", kind: "Is free right now", outcome: "Answered",
                                     shared: "Sam is free right now, until 10:30 AM.", reason: "", note: "")]
        }
        model.state = s
        model.loaded = true
        return model
    }

    private func call(_ method: String, _ path: String, body: [String: Any]? = nil) async -> (Any?, String?) {
        guard live else { return (nil, nil) }
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent(path))
        req.httpMethod = method
        req.timeoutInterval = 30
        // Every delegate route, the GET included, is native-only: JSON content type, no browser headers.
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let body {
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              let http = response as? HTTPURLResponse else {
            return (nil, "Harbor's service isn't answering. Try again in a moment.")
        }
        let json = try? JSONSerialization.jsonObject(with: data)
        if http.statusCode == 200 { return (json, nil) }
        let detail = (json as? [String: Any])?["detail"] as? String
        return (nil, detail ?? "That didn't work. Try again.")
    }

    func refresh() async {
        guard live else { return }
        let (json, error) = await call("GET", "delegate")
        if let parsed = DelegateParse.state(json) {
            state = parsed
            problem = nil
        } else if !loaded {
            problem = error ?? "Harbor's service isn't answering. Try again in a moment."
        }
        loaded = true
    }

    private func send(_ path: String, _ body: [String: Any]) async {
        guard live else { return }
        busy = true
        defer { busy = false }
        let (json, error) = await call("POST", path, body: body)
        if let parsed = DelegateParse.state(json) {
            state = parsed
            note = nil
        } else {
            note = error
            await refresh()
        }
    }

    func setSettings(_ change: [String: Any]) async { await send("delegate/settings", change) }

    func setPlatform(_ id: String, enabled: Bool? = nil, inChannel: Bool? = nil) async {
        var row: [String: Any] = [:]
        if let enabled { row["enabled"] = enabled }
        if let inChannel { row["in_channel"] = inChannel }
        await setSettings(["platforms": [id: row]])
    }

    func setKind(_ id: String, on: Bool) async { await setSettings(["kinds": [id: on]]) }

    func answerAsk(_ id: String, _ decision: String) async { await send("delegate/asks/\(id)", ["decision": decision]) }

    func answerRequest(_ id: String, approve: Bool) async {
        await send("delegate/requests/\(id)", ["decision": approve ? "approve" : "decline"])
    }

    func addPerson(platform: String, workspace: String, askerID: String, name: String, block: Bool) async {
        await send("delegate/people", ["action": block ? "block" : "add", "platform": platform,
                                       "workspace_id": workspace, "asker_id": askerID, "name": name])
    }

    func removePerson(_ key: String) async { await send("delegate/people", ["action": "remove", "key": key]) }

    func setAutoAccept(_ key: String, on: Bool) async {
        await send("delegate/people", ["action": "auto_accept", "key": key, "on": on])
    }

    func clearNote(_ id: String?) async {
        await send("delegate/notes/clear", id.map { ["id": $0] } ?? [:])
    }

    func clearLog() async { await send("delegate/log/clear", [:]) }

    /// Start over after damage: the service keeps the damaged file aside and begins empty.
    func startOver() async { await send("delegate/state/reset", [:]) }
}

import Foundation

/// One token field a platform asks for (service/platforms/base.py CredentialField).
struct PlatformField: Identifiable, Equatable {
    var account: String
    var label: String
    var prefix = ""
    var help = ""
    var optional = false
    var id: String { account }
}

/// A chat, group or channel the account can see (base.Channel). No message text.
struct PlatformChannel: Identifiable, Hashable {
    var id: String
    var label: String
    var kind = "channel"        // dm | group | channel
    var groupID = ""            // a Slack workspace or Discord server
    var groupLabel = ""
    /// Picked, but the platform's last complete listing no longer shows it. Kept
    /// (with its messages) until the owner removes it; never dropped silently.
    var missing = false

    /// What kind of chat this is, from the platform's own field, never the name:
    /// a person called "#general" is still a direct message.
    var kindWord: String {
        switch kind {
        case "dm": return "Direct message"
        case "group": return "Group"
        default: return "Channel"
        }
    }
}

/// One connected-app platform as GET /platforms describes it. Everything the
/// Apps section shows comes from here, so a new platform needs no new Swift UI.
struct PlatformInfo: Identifiable, Equatable {
    var id: String
    var label: String
    var canSend = false
    var hasChannels = true
    var delegate = false
    var nativeReader = false
    var setupKind = "tokens"            // tokens | full_disk_access
    var fields: [PlatformField] = []
    var steps: [String] = []
    var connected = false
    var state = "not_connected"         // not_connected | connecting | connected | error
    var detail = ""
    var accountLabel = ""
    var storeState = "not_connected"    // syncing | ready | unavailable | not_connected
    var storeReason = ""
    var storeReasonKind = ""
    var stale = false
    var messageCount = 0
    /// Keychain account -> whether a token is saved there. Never the token.
    var saved: [String: Bool] = [:]
    var discovered = 0
    var selectedCount = 0
    /// Three-state capability mode for WhatsApp ("off" | "read_only" | "read_and_send"); empty for other platforms.
    var mode = ""
    var sendAllowedByBuild = false

    var anySaved: Bool { saved.values.contains(true) }

    /// The status line under the platform's name.
    var statusLine: String {
        if !connected { return detail.isEmpty ? "Not connected" : detail }
        let base = accountLabel.isEmpty ? "Connected" : "Connected to \(accountLabel)"
        let who = mode == "read_only" ? "\(base) (read-only)" : base
        switch storeState {
        case "syncing": return who + " · reading…"
        case "unavailable": return storeReason.isEmpty ? who + " · can't read right now" : storeReason
        default:
            if selectedCount == 0 { return who + " · no chats picked yet" }
            return who + " · \(selectedCount) chat\(selectedCount == 1 ? "" : "s") picked" + (stale ? " · not current" : "")
        }
    }
}

/// Parsing and grouping, kept free of the network so tests and fixtures use them.
enum PlatformsParse {
    static func platforms(_ json: Any?) -> [PlatformInfo]? {
        guard let root = json as? [String: Any], let rows = root["platforms"] as? [[String: Any]] else { return nil }
        return rows.compactMap(platform)
    }

    static func platform(_ row: [String: Any]) -> PlatformInfo? {
        guard let id = row["id"] as? String, let label = row["label"] as? String else { return nil }
        var info = PlatformInfo(id: id, label: label)
        let caps = row["capabilities"] as? [String: Any] ?? [:]
        info.canSend = caps["can_send"] as? Bool ?? false
        info.hasChannels = caps["has_channels"] as? Bool ?? true
        info.delegate = caps["delegate"] as? Bool ?? false
        info.nativeReader = caps["native_reader"] as? Bool ?? false
        let setup = row["setup"] as? [String: Any] ?? [:]
        info.setupKind = setup["kind"] as? String ?? "tokens"
        info.steps = setup["steps"] as? [String] ?? []
        info.fields = (setup["fields"] as? [[String: Any]] ?? []).compactMap { field in
            guard let account = field["account"] as? String, let label = field["label"] as? String else { return nil }
            return PlatformField(account: account, label: label, prefix: field["prefix"] as? String ?? "",
                                 help: field["help"] as? String ?? "", optional: field["optional"] as? Bool ?? false)
        }
        let status = row["status"] as? [String: Any] ?? [:]
        info.connected = status["connected"] as? Bool ?? false
        info.state = status["state"] as? String ?? "not_connected"
        info.detail = status["detail"] as? String ?? ""
        info.accountLabel = status["account_label"] as? String ?? ""
        let store = row["store"] as? [String: Any] ?? [:]
        info.storeState = store["state"] as? String ?? "not_connected"
        info.storeReason = store["reason"] as? String ?? ""
        info.storeReasonKind = store["reason_kind"] as? String ?? ""
        info.stale = store["stale"] as? Bool ?? false
        info.messageCount = store["count"] as? Int ?? 0
        info.saved = row["credentials"] as? [String: Bool] ?? [:]
        let channels = row["channels"] as? [String: Any] ?? [:]
        info.discovered = channels["discovered"] as? Int ?? 0
        info.selectedCount = channels["selected"] as? Int ?? 0
        info.mode = row["mode"] as? String ?? ""
        info.sendAllowedByBuild = row["send_allowed_by_build"] as? Bool ?? info.canSend
        return info
    }

    static func channels(_ json: Any?) -> (channels: [PlatformChannel], selected: Set<String>, revision: Int)? {
        guard let root = json as? [String: Any], let rows = root["channels"] as? [[String: Any]] else { return nil }
        let missing = Set(root["missing"] as? [String] ?? [])
        let channels: [PlatformChannel] = rows.compactMap { row in
            guard let id = row["id"] as? String, !id.isEmpty else { return nil }
            return PlatformChannel(id: id, label: row["label"] as? String ?? id, kind: row["kind"] as? String ?? "channel",
                                   groupID: row["group_id"] as? String ?? "", groupLabel: row["group_label"] as? String ?? "",
                                   missing: missing.contains(id))
        }
        return (channels, Set(root["selected"] as? [String] ?? []), root["revision"] as? Int ?? 0)
    }

    /// The picker's groups: by server or workspace when there is more than one,
    /// otherwise direct messages, groups and channels. Labels sorted within a group.
    static func grouped(_ channels: [PlatformChannel]) -> [(title: String, channels: [PlatformChannel])] {
        let servers = Set(channels.map(\.groupID).filter { !$0.isEmpty })
        var groups: [(String, [PlatformChannel])] = []
        if servers.count > 1 {
            var order: [String] = []
            var byServer: [String: [PlatformChannel]] = [:]
            for channel in channels {
                let title = channel.groupLabel.isEmpty ? "Other" : channel.groupLabel
                if byServer[title] == nil { order.append(title) }
                byServer[title, default: []].append(channel)
            }
            groups = order.map { ($0, byServer[$0] ?? []) }
        } else {
            for (kind, title) in [("dm", "Direct messages"), ("group", "Groups"), ("channel", "Channels")] {
                let members = channels.filter { $0.kind == kind }
                if !members.isEmpty { groups.append((title, members)) }
            }
        }
        return groups.map { ($0.0, $0.1.sorted { $0.label.localizedCaseInsensitiveCompare($1.label) == .orderedAscending }) }
    }

    /// The channels whose label matches `filter` (case-insensitive); all when empty.
    static func filtered(_ channels: [PlatformChannel], _ filter: String) -> [PlatformChannel] {
        let wanted = filter.trimmingCharacters(in: .whitespaces)
        guard !wanted.isEmpty else { return channels }
        return channels.filter { $0.label.localizedCaseInsensitiveContains(wanted) }
    }
}

/// The Apps section's state: the service's platform list, each platform's
/// channels and the owner's selection. Selections are delivered like
/// PrivacySyncChannel's: each change gets a revision, is retried until the
/// service answers with that revision, and shows as pending until then.
@MainActor
final class PlatformsModel: ObservableObject {
    static let shared = PlatformsModel()

    @Published var platforms: [PlatformInfo] = []
    @Published var loaded = false
    @Published var problem: String?
    @Published var channels: [String: [PlatformChannel]] = [:]
    @Published var selected: [String: Set<String>] = [:]
    /// Platforms whose selection the service has not confirmed yet.
    @Published var pending: Set<String> = []
    @Published var busy: Set<String> = []
    /// Per platform, the last plain sentence about a connect or a token save.
    @Published var notes: [String: String] = [:]

    private var revisions: [String: Int] = [:]
    let live: Bool
    /// Asks the app to read a native-reader platform now (AppDelegate sets it to
    /// the sync_assistant_sources_now path). Nil in fixtures.
    var syncNative: ((String) -> Void)?

    init(live: Bool = true) { self.live = live }

    /// A fixture's state; never contacts the service.
    static func fixture(_ platforms: [PlatformInfo], channels: [String: [PlatformChannel]] = [:],
                        selected: [String: Set<String>] = [:]) -> PlatformsModel {
        let model = PlatformsModel(live: false)
        model.platforms = platforms
        model.channels = channels
        model.selected = selected
        model.loaded = true
        return model
    }

    /// The render fixtures' state, all of it invented. Known: Slack connected with
    /// two workspaces' channels (two picked), Discord with a token but not
    /// connected, WhatsApp waiting for Full Disk Access. New: nothing connected.
    static func sample(known: Bool) -> PlatformsModel {
        let slackFields = [
            PlatformField(account: "slack-user", label: "User token", prefix: "xoxp-",
                          help: "Reads and sends as you."),
            PlatformField(account: "slack-bot", label: "Bot token", prefix: "xoxb-",
                          help: "Lets people ask Harbor.", optional: true),
        ]
        var slack = PlatformInfo(id: "slack", label: "Slack", canSend: true, delegate: true, fields: slackFields,
                                 steps: ["Create a Slack app for your workspace.", "Paste its tokens here."])
        var discord = PlatformInfo(id: "discord", label: "Discord", canSend: true, delegate: true,
                                   fields: [PlatformField(account: "discord-bot", label: "Bot token",
                                                          help: "Your Discord bot's token.")])
        var whatsapp = PlatformInfo(id: "whatsapp", label: "WhatsApp", canSend: true, nativeReader: true,
                                    setupKind: "full_disk_access")
        var channels: [String: [PlatformChannel]] = [:]
        var selected: [String: Set<String>] = [:]
        if known {
            slack.connected = true
            slack.state = "connected"
            slack.accountLabel = "Harbor Test Co"
            slack.storeState = "ready"
            slack.saved = ["slack-user": true, "slack-bot": false]
            slack.discovered = 5
            slack.selectedCount = 2
            channels["slack"] = [
                PlatformChannel(id: "C01", label: "#design", kind: "channel", groupID: "T1", groupLabel: "Harbor Test Co"),
                PlatformChannel(id: "C02", label: "#launch-plans", kind: "channel", groupID: "T1", groupLabel: "Harbor Test Co"),
                PlatformChannel(id: "D01", label: "Robin Example", kind: "dm", groupID: "T1", groupLabel: "Harbor Test Co"),
                PlatformChannel(id: "C03", label: "#general", kind: "channel", groupID: "T2", groupLabel: "Weekend Club"),
                PlatformChannel(id: "C04", label: "#hiking", kind: "channel", groupID: "T2", groupLabel: "Weekend Club"),
            ]
            selected["slack"] = ["C01", "D01"]
            discord.saved = ["discord-bot": true]
            discord.detail = "Discord isn't available in this build yet."
            whatsapp.storeReasonKind = "full_disk_access"
        }
        // A build without WhatsApp shows no WhatsApp card (its service lists none).
        return fixture(BuildFeatures.whatsApp ? [whatsapp, slack, discord] : [slack, discord],
                       channels: channels, selected: selected)
    }

    private func url(_ path: String) -> URL { HarborClient.baseURL.appendingPathComponent(path) }

    private func request(_ method: String, _ path: String, body: [String: Any]? = nil,
                         timeout: TimeInterval = 20) async -> Any? {
        guard live else { return nil }
        var req = URLRequest(url: url(path))
        req.httpMethod = method
        req.timeoutInterval = timeout
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200 else { return nil }
        return try? JSONSerialization.jsonObject(with: data)
    }

    func refresh() async {
        guard live else { return }
        if let list = PlatformsParse.platforms(await request("GET", "platforms")) {
            platforms = list
            problem = nil
        } else if !loaded {
            problem = "Harbor's service isn't answering. Try again in a moment."
        }
        loaded = true
    }

    /// The chats Harbor holds. `rediscover` first asks the platform again: a
    /// native-only POST, since it reaches out to the platform (GETs read only).
    func loadChannels(_ id: String, rediscover: Bool = false) async {
        guard live else { return }
        let reply = rediscover
            ? await request("POST", "platforms/\(id)/channels/refresh", body: [:], timeout: 60)
            : await request("GET", "platforms/\(id)/channels", timeout: 30)
        guard let parsed = PlatformsParse.channels(reply) else { return }
        channels[id] = parsed.channels
        if !pending.contains(id) { selected[id] = parsed.selected }
        revisions[id] = max(revisions[id] ?? 0, parsed.revision)
    }

    /// Change the selection now on screen, then deliver it until the service confirms.
    func setSelected(_ id: String, _ ids: Set<String>) {
        selected[id] = ids
        guard live else { return }
        let revision = PlatformSelectionSync.nextRevision(after: revisions[id] ?? 0)
        revisions[id] = revision
        pending.insert(id)
        deliveryTasks[id]?.cancel()
        deliveryTasks[id] = Task { await deliver(id, ids, revision: revision) }
    }

    /// Exponential backoff for retrying a pending channel selection delivery.
    static func retryDelay(attempt: Int) -> TimeInterval {
        switch attempt {
        case ...0: return 2
        case 1: return 4
        case 2: return 8
        case 3: return 16
        default: return 30
        }
    }

    private var readNowTasks: [String: Task<Void, Never>] = [:]
    private var deliveryTasks: [String: Task<Void, Never>] = [:]
    private(set) var isVisible = true
    private var pausedDeliveries: [String: (Set<String>, Int)] = [:]

    /// Pause background retries when the Apps settings page or notch closes, and
    /// resume any pending deliveries once when it becomes visible again.
    func setVisible(_ visible: Bool) {
        guard isVisible != visible else { return }
        isVisible = visible
        if !visible {
            for task in readNowTasks.values { task.cancel() }
            readNowTasks.removeAll()
            for task in deliveryTasks.values { task.cancel() }
            deliveryTasks.removeAll()
        } else {
            let resume = pausedDeliveries
            pausedDeliveries.removeAll()
            for (id, pair) in resume where revisions[id] == pair.1 {
                deliveryTasks[id] = Task { await deliver(id, pair.0, revision: pair.1) }
            }
        }
    }

    /// Sends the choice until the service holds its revision. A late or outrun
    /// change is sent once more above the service's revision; after that the
    /// section shows what the service holds instead of retrying forever
    /// (PlatformSelectionSync). A newer change stops this one.
    private func deliver(_ id: String, _ ids: Set<String>, revision first: Int) async {
        var revision = first
        var resent = false
        var attempt = 0
        while revisions[id] == revision && !Task.isCancelled {
            guard isVisible else {
                pausedDeliveries[id] = (ids, revision)
                return
            }
            let reply = await request("POST", "platforms/\(id)/channels",
                                      body: ["selected": Array(ids).sorted(), "revision": revision]) as? [String: Any]
            guard revisions[id] == revision && !Task.isCancelled else { return }
            switch PlatformSelectionSync.outcome(reply: reply, sent: revision, resent: resent) {
            case .retry:
                let delay = Self.retryDelay(attempt: attempt)
                attempt += 1
                try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                if Task.isCancelled || !isVisible {
                    pausedDeliveries[id] = (ids, revision)
                    return
                }
            case .confirmed(let held):
                pausedDeliveries[id] = nil
                deliveryTasks[id] = nil
                pending.remove(id)
                selected[id] = held
                if platforms.first(where: { $0.id == id })?.nativeReader == true {
                    // The newly picked chats' messages are read now, not at the next tick.
                    await readNow(id, untilChats: false)
                }
                await refresh()
                return
            case .resend(let next):
                resent = true
                attempt = 0
                revision = next
                revisions[id] = next
            case .adopt(let held, let chosen):
                pausedDeliveries[id] = nil
                deliveryTasks[id] = nil
                revisions[id] = held
                pending.remove(id)
                selected[id] = chosen
                notes[id] = "Harbor kept the chats it already had. Pick again if that isn't what you want."
                await refresh()
                return
            }
        }
    }

    /// A native reader's read now (the sync_assistant_sources_now path). Right after
    /// turning it on, the chat list is looked for again a few times with gentle
    /// backoff, cancelled immediately if the view is hidden.
    private func readNow(_ id: String, untilChats: Bool) async {
        guard live, let syncNative else { return }
        syncNative(id)
        guard untilChats else { return }
        readNowTasks[id]?.cancel()
        let task = Task { [weak self] in
            let delays: [TimeInterval] = [1.5, 2, 3, 4, 5, 5]
            for delay in delays {
                guard let self, !Task.isCancelled, self.isVisible else { return }
                try? await Task.sleep(nanoseconds: UInt64(delay * 1_000_000_000))
                guard !Task.isCancelled, self.isVisible else { return }
                await self.loadChannels(id)
                if !(self.channels[id] ?? []).isEmpty { return }
            }
        }
        readNowTasks[id] = task
        await task.value
        if readNowTasks[id] == task { readNowTasks[id] = nil }
    }

    /// Save one token in the Keychain (never sent to the service), then ask the
    /// service to connect, which reads it from the Keychain.
    func saveToken(_ token: String, field: PlatformField, platform: String) async -> Bool {
        do {
            try PlatformCredentialStore.save(token, account: field.account, prefix: field.prefix)
        } catch {
            notes[platform] = error.localizedDescription
            return false
        }
        notes[platform] = "Saved in your Keychain."
        await connect(platform)
        return true
    }

    func connect(_ id: String) async {
        await connect(id, mode: nil)
    }

    func connect(_ id: String, mode: String?) async {
        busy.insert(id)
        defer { busy.remove(id) }
        let payload: [String: Any] = mode.map { ["mode": $0] } ?? [:]
        let reply = await request("POST", "platforms/\(id)/connect", body: payload) as? [String: Any]
        if live && reply == nil { notes[id] = "Harbor couldn't reach its service. Try again." }
        if let reply, let info = PlatformsParse.platform(reply) {
            replace(info)
            if !info.connected, !info.detail.isEmpty { notes[id] = info.detail }
            if info.connected {
                notes[id] = nil
                await loadChannels(id, rediscover: true)
                if info.nativeReader { await readNow(id, untilChats: true) }
            }
        }
    }

    func setMode(_ id: String, mode: String) async {
        busy.insert(id)
        defer { busy.remove(id) }
        let reply = await request("POST", "platforms/\(id)/mode", body: ["mode": mode]) as? [String: Any]
        if live && reply == nil {
            notes[id] = "Harbor couldn't reach its service. Try again."
            return
        }
        if let reply, let info = PlatformsParse.platform(reply) {
            replace(info)
            if reply["ok"] as? Bool != true, let err = reply["error"] as? String, !err.isEmpty {
                notes[id] = err
            } else {
                notes[id] = nil
                if info.connected && info.nativeReader { await readNow(id, untilChats: false) }
            }
        }
    }

    /// Disconnect & erase: the Keychain items go first, here, then the service
    /// stops listening and erases the messages and the selection.
    func disconnectAndErase(_ id: String) async {
        busy.insert(id)
        defer { busy.remove(id) }
        for field in platforms.first(where: { $0.id == id })?.fields ?? [] {
            PlatformCredentialStore.remove(account: field.account)
        }
        revisions[id] = (revisions[id] ?? 0) + 1   // stops a selection still being delivered
        pending.remove(id)
        channels[id] = []
        selected[id] = []
        if let reply = await request("POST", "platforms/\(id)/disconnect", body: [:]) as? [String: Any],
           let info = PlatformsParse.platform(reply) {
            replace(info)
            notes[id] = "Disconnected. Harbor erased its \(info.label) messages and choices."
        } else if live {
            notes[id] = "The tokens are removed, but Harbor's service didn't answer, so its messages aren't erased "
                + "yet. Try Disconnect & erase again in a moment."
            await refresh()
        }
    }

    private func replace(_ info: PlatformInfo) {
        if let index = platforms.firstIndex(where: { $0.id == info.id }) {
            platforms[index] = info
        } else {
            platforms.append(info)
        }
    }
}

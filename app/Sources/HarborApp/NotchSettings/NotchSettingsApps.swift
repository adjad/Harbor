import AppKit
import SwiftUI

/// Apps: WhatsApp, Slack and Discord, used the way Messages is. Each platform the
/// service lists (GET /platforms) gets a card: its status, how to connect it
/// (tokens typed here go straight to the Keychain, never to the service; for
/// WhatsApp, Full Disk Access), Disconnect & erase asked in place, and the picker
/// of chats Harbor may read. Nothing is read until a chat is picked, and turning
/// one off erases what Harbor kept from it (service/platforms).
///
/// Driven entirely by the service's list: a new platform needs no Swift here.
struct NotchSettingsApps: View {
    /// Held, not observed: nothing here reads the notch model's changing state, so a
    /// streamed token or a sync tick no longer redraws this section.
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    /// When set, shows only this platform (used by Accounts sub-pages).
    let onlyPlatformID: String?
    /// Whether to include the inline "People can ask Harbor" card.
    let showDelegate: Bool
    @StateObject private var apps: PlatformsModel
    /// The platform whose Disconnect & erase is being asked about, in its card.
    @State private var erasing: String?
    /// What is typed into each token field, by Keychain account; emptied once saved.
    @State private var typed: [String: String] = [:]
    /// The platform whose chat list is open, and its filter text.
    @State private var picking: String?
    @State private var filter = ""

    /// A list longer than this gets a filter field.
    static let filterAbove = 12

    /// Where what Harbor reads from these apps can go. view_chats results are
    /// personal data like Messages (service/model_only.py): a cloud model in use
    /// gets the message text it is given to answer.
    static let cloudNote = "When a cloud model is in use (Settings \u{203A} Models), the messages Harbor reads "
        + "to answer you can go to that cloud provider, including other people's messages."

    /// WhatsApp has no official API for a person's own account (docs/platforms.md › WhatsApp).
    /// Reading is 100% local SQLite (Full Disk Access, zero automation/scraping); sending is
    /// an optional Accessibility opt-in.
    static let whatsAppNote = "WhatsApp reading is 100% local: Harbor opens WhatsApp's own SQLite database "
        + "on this Mac read-only via \(PrivacyNames.fullDiskAccess), with zero automation, scraping, or unofficial "
        + "network clients. Optional sending opens WhatsApp's link and presses Return via \(PrivacyNames.accessibility) "
        + "— WhatsApp's terms may not permit automated sending, so sending stays off unless you opt in."

    /// Disconnect & erase: what goes (service/platforms/api.py disconnect: the stored
    /// messages, the chat list and choices, learned names, Keychain items) and the
    /// copies elsewhere in Harbor that stay (PRIVACY.md lists the same ones). Only Slack
    /// and Discord have the "People can ask Harbor" bot and its record.
    static func eraseMessage(_ label: String) -> String {
        let bot = label == "WhatsApp" ? "" : " and the People can ask Harbor record"
        return "Harbor stops reading \(label), deletes the messages it kept, the chats you picked and the names "
            + "it learned, and removes its tokens from your Keychain. \(label) itself is untouched. "
            + "Earlier Ask chats that quoted its messages, the Learn from my use log, the action log, "
            + "memory facts learned from them\(bot) stay: delete those separately."
    }

    @MainActor
    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset,
         onlyPlatformID: String? = nil, showDelegate: Bool = true) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        self.onlyPlatformID = onlyPlatformID
        self.showDelegate = showDelegate
        _apps = StateObject(wrappedValue: preset.apps ?? PlatformsModel.shared)
        _picking = State(initialValue: preset.appsPicking)
    }

    var body: some View {
        let visiblePlatforms = onlyPlatformID.map { id in apps.platforms.filter { $0.id == id } } ?? apps.platforms
        VStack(alignment: .leading, spacing: 12) {
            if !apps.loaded {
                NotchSettingsChrome.card {
                    NotchSettingsRow("Apps", help: "Harbor is reading which apps are connected.") {
                        Text(refreshes ? "Checking your apps…" : "Not checked yet")
                    } control: {
                        if refreshes { NotchSettingsChrome.spinner }
                    }
                }
            } else if let problem = apps.problem {
                NotchSettingsChrome.card {
                    NotchSettingsRow("Apps", help: "Harbor's service didn't answer.", detailLines: nil) {
                        Text(problem)
                    } control: {
                        NotchSettingsChrome.pill("Check") { Task { await apps.refresh() } }
                    }
                }
            }
            ForEach(visiblePlatforms) { platform in
                if onlyPlatformID == nil {
                    NotchSettingsChrome.groupTitle(platform.label)
                }
                NotchSettingsChrome.card { platformBlock(platform) }
            }
            if showDelegate {
                // MARK: Slot — "People can ask Harbor"
                NotchAppsDelegateSlot(apps: apps, refreshes: refreshes)
            }
        }
        .onAppear { apps.setVisible(true) }
        .onDisappear { apps.setVisible(false) }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in
            guard refreshes, apps.isVisible else { return }
            Task { await apps.refresh() }
        }
        .task {
            guard refreshes else { return }
            await apps.refresh()
            for platform in apps.platforms where platform.connected && platform.hasChannels {
                await apps.loadChannels(platform.id)
            }
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 30_000_000_000)
                guard !Task.isCancelled else { return }
                await apps.refresh()
            }
        }
    }

    // MARK: One platform

    @ViewBuilder private func platformBlock(_ platform: PlatformInfo) -> some View {
        if erasing == platform.id {
            NotchSettingsChrome.confirm(
                "Disconnect \(platform.label) and erase it from Harbor?",
                message: Self.eraseMessage(platform.label),
                confirmTitle: "Erase", destructive: true,
                confirm: {
                    erasing = nil
                    if picking == platform.id { picking = nil }
                    Task { await apps.disconnectAndErase(platform.id) }
                },
                cancel: { erasing = nil })
        } else {
            statusRow(platform)
            if let note = apps.notes[platform.id] { NotchSettingsChrome.note(note) }
            NotchSettingsChrome.note(Self.cloudNote)
            if platform.id == "whatsapp" { NotchSettingsChrome.note(Self.whatsAppNote, tone: .warn) }
            if platform.setupKind == "full_disk_access" {
                NotchSettingsChrome.hairline
                accessRow(platform)
                if platform.id == "whatsapp" && platform.connected {
                    NotchSettingsChrome.hairline
                    whatsAppSendRow(platform)
                }
            } else {
                ForEach(platform.fields.filter { !platform.connected || !(platform.saved[$0.account] ?? false) }) { field in
                    NotchSettingsChrome.hairline
                    tokenRow(field, platform: platform)
                }
            }
            if !platform.connected, !platform.steps.isEmpty {
                NotchSettingsChrome.note(platform.steps.enumerated()
                    .map { "\($0.offset + 1). \($0.element)" }.joined(separator: "\n"))
            }
            if platform.connected && platform.hasChannels {
                NotchSettingsChrome.hairline
                chatsRow(platform)
                if picking == platform.id { picker(platform) }
            }
        }
    }

    private func statusRow(_ platform: PlatformInfo) -> some View {
        let good = platform.connected && platform.storeState != "unavailable"
        return NotchSettingsRow(platform.label, help: "Harbor reads only the \(platform.label) chats you pick, "
                                + "and asks before it sends anything.", detailLines: nil) {
            NotchSettingsChrome.status(platform.statusLine,
                                       symbol: good ? "checkmark.circle.fill" : "circle.dashed",
                                       tone: good ? .good : (platform.connected ? .warn : .plain))
        } control: {
            HStack(spacing: 6) {
                if apps.busy.contains(platform.id) { NotchSettingsChrome.spinner }
                if Self.canConnectSaved(platform) {
                    NotchSettingsChrome.pill("Connect", primary: true) { Task { await apps.connect(platform.id) } }
                        .disabled(apps.busy.contains(platform.id))
                        .help("Connects \(platform.label) again with the token saved in your Keychain.")
                        .accessibilityLabel("Connect \(platform.label)")
                }
                if platform.connected || platform.anySaved {
                    NotchSettingsChrome.dangerPill("Disconnect & erase…") { erasing = platform.id }
                        .help("Stops reading \(platform.label), erases what Harbor kept and removes its tokens. Asks first.")
                        .accessibilityLabel("Disconnect and erase \(platform.label)")
                }
            }
        }
    }

    /// Every required token is saved but the platform isn't connected (a failed connect, or a
    /// reconnect at start that the service doesn't retry): Connect tries again with them.
    static func canConnectSaved(_ platform: PlatformInfo) -> Bool {
        guard !platform.connected, platform.setupKind != "full_disk_access",
              platform.state != "connecting" else { return false }
        let required = platform.fields.filter { !$0.optional }
        return !required.isEmpty && required.allSatisfy { platform.saved[$0.account] ?? false }
    }

    /// One token: typed into a secure field, saved to the Keychain from here.
    private func tokenRow(_ field: PlatformField, platform: PlatformInfo) -> some View {
        let text = Binding(get: { typed[field.account] ?? "" }, set: { typed[field.account] = $0 })
        let saved = platform.saved[field.account] ?? false
        return NotchSettingsRow(field.label + (field.optional ? " (optional)" : ""), help: field.help, detailLines: nil) {
            Text(saved ? "Saved in your Keychain." : field.help)
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.field(field.prefix.isEmpty ? "Paste token" : field.prefix + "…", text: text,
                                          label: "\(platform.label) \(field.label)", width: 170, secure: true,
                                          monospaced: true)
                NotchSettingsChrome.pill(saved ? "Replace" : "Save", primary: true) {
                    let token = typed[field.account] ?? ""
                    guard !token.isEmpty else { return }
                    Task {
                        if await apps.saveToken(token, field: field, platform: platform.id) {
                            typed[field.account] = ""
                        }
                    }
                }
                .disabled(text.wrappedValue.isEmpty || apps.busy.contains(platform.id))
            }
        }
    }

    /// A platform read on this Mac (WhatsApp): Files & Folders (macOS 27.4+) or Full Disk Access instead of tokens.
    private func accessRow(_ platform: PlatformInfo) -> some View {
        let blocked = platform.storeReasonKind == "full_disk_access"
        let accessName = PrivacyNames.fullDiskAccess
        let blockedText = PrivacyNames.usesFilesAndFolders
            ? "Harbor can't read \(platform.label) yet: click Find Folder to drag WhatsApp's folder into \(accessName) › Harbor (ⓘ) › + (or show it in Finder)."
            : "Harbor can't read \(platform.label) yet: turn on \(accessName) for Harbor."
        return NotchSettingsRow(accessName, help: "Harbor reads \(platform.label)'s own store on this Mac; "
                                + "macOS asks for \(accessName) first.", detailLines: nil) {
            Text(blocked ? blockedText
                 : platform.connected ? "Harbor reads \(platform.label)'s store on this Mac."
                 : "Turn this on to let Harbor read the \(platform.label) chats you pick from this Mac.")
        } control: {
            HStack(spacing: 6) {
                if blocked || !platform.connected {
                    if PrivacyNames.usesFilesAndFolders && platform.id == "whatsapp" {
                        NotchSettingsChrome.pill("Find Folder…") {
                            ProtectedFolderHelperController.shared.show(targets: [.whatsapp])
                            Permissions.openSettingsPaneOnly(Permissions.fullDiskAccessPane)
                        }
                        .help("Opens a floating helper with WhatsApp's folder ready to drag into System Settings or reveal in Finder")
                    }
                    NotchSettingsChrome.pill("Open Privacy Settings") {
                        if PrivacyNames.usesFilesAndFolders && platform.id == "whatsapp" {
                            Permissions.openSettingsPaneOnly(Permissions.fullDiskAccessPane)
                        } else {
                            Permissions.openSettingsPane(Permissions.fullDiskAccessPane)
                        }
                    }
                }
                if !platform.connected {
                    NotchSettingsChrome.pill(platform.id == "whatsapp" ? "Turn on (Read-only)" : "Turn on",
                                             primary: true) {
                        Task { await apps.connect(platform.id, mode: platform.id == "whatsapp" ? "read_only" : nil) }
                    }
                    .disabled(apps.busy.contains(platform.id))
                }
            }
        }
    }

    /// Explicit opt-in for Accessibility-driven WhatsApp sending, kept separate from
    /// 100% local read-only SQLite indexing.
    private func whatsAppSendRow(_ platform: PlatformInfo) -> some View {
        let sendingOn = platform.mode == "read_and_send"
        let allowed = platform.sendAllowedByBuild
        return NotchSettingsRow("Allow WhatsApp sending",
                                help: "Reading is 100% local via \(PrivacyNames.fullDiskAccess). Sending uses \(PrivacyNames.accessibility) to press Send in WhatsApp and requires explicit opt-in.",
                                detailLines: nil) {
            Text(!allowed ? "Read-only build: WhatsApp reading works 100% locally; automated sending is disabled."
                 : sendingOn ? "Sending enabled (requires \(PrivacyNames.accessibility)). Harbor always asks on a card before sending."
                 : "Off (read-only safe tier). Brief, Ask and Search read picked chats 100% locally.")
        } control: {
            Toggle("Allow WhatsApp sending", isOn: Binding(
                get: { sendingOn },
                set: { on in
                    guard allowed, !apps.busy.contains(platform.id) else { return }
                    Task { await apps.setMode(platform.id, mode: on ? "read_and_send" : "read_only") }
                }))
                .labelsHidden()
                .toggleStyle(NotchSwitch())
                .disabled(!allowed || apps.busy.contains(platform.id))
        }
    }

    // MARK: Chats

    private func chatsRow(_ platform: PlatformInfo) -> some View {
        let picked = apps.selected[platform.id]?.count ?? platform.selectedCount
        let known = apps.channels[platform.id]?.count ?? platform.discovered
        return NotchSettingsRow("Chats Harbor reads", help: "Harbor keeps messages only from these. Turning one "
                                + "off erases what Harbor kept from it.", detailLines: nil) {
            Text(apps.pending.contains(platform.id) ? "Saving your choice · Harbor retries until the service confirms."
                 : picked == 0 ? "None yet. Harbor reads nothing until you pick."
                 : "\(picked) of \(known) picked")
        } control: {
            HStack(spacing: 6) {
                if picking == platform.id {
                    NotchSettingsChrome.pill("Refresh list") { Task { await apps.loadChannels(platform.id, rediscover: true) } }
                }
                NotchSettingsChrome.pill(picking == platform.id ? "Done" : "Choose…", primary: picking != platform.id) {
                    if picking == platform.id {
                        picking = nil
                    } else {
                        picking = platform.id
                        filter = ""
                        if refreshes { Task { await apps.loadChannels(platform.id) } }
                    }
                }
            }
        }
    }

    @ViewBuilder private func picker(_ platform: PlatformInfo) -> some View {
        let all = apps.channels[platform.id] ?? []
        let chosen = apps.selected[platform.id] ?? []
        if all.isEmpty {
            NotchSettingsChrome.note("No chats found yet. Try Refresh list in a moment.")
        } else {
            if all.count > Self.filterAbove {
                NotchSettingsChrome.field("Filter", text: $filter, label: "Filter \(platform.label) chats", width: nil)
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 8)
            }
            let shown = PlatformsParse.filtered(all, filter)
            ForEach(PlatformsParse.grouped(shown), id: \.title) { group in
                groupHeader(group.title, ids: Set(group.channels.map(\.id)), platform: platform.id, chosen: chosen)
                ForEach(group.channels) { channel in
                    channelRow(channel, platform: platform.id, chosen: chosen)
                }
            }
            if shown.isEmpty { NotchSettingsChrome.note("No chat matches “\(filter)”.") }
            NotchSettingsChrome.note("Turning a chat off erases the messages Harbor kept from it.")
        }
    }

    private func groupHeader(_ title: String, ids: Set<String>, platform: String, chosen: Set<String>) -> some View {
        HStack(spacing: 6) {
            Text(title).font(.harbor(.footnote, weight: .semibold)).foregroundStyle(Theme.textMuted)
                .textCase(.uppercase).accessibilityAddTraits(.isHeader)
            Spacer(minLength: 6)
            NotchSettingsChrome.pill("All") { apps.setSelected(platform, chosen.union(ids)) }
                .accessibilityLabel("Pick every chat in \(title)")
            NotchSettingsChrome.pill("None") { apps.setSelected(platform, chosen.subtracting(ids)) }
                .accessibilityLabel("Pick no chat in \(title)")
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.top, 8).padding(.bottom, 4)
    }

    private func channelRow(_ channel: PlatformChannel, platform: String, chosen: Set<String>) -> some View {
        HStack(spacing: 8) {
            // The kind comes from the platform's field, so a name can't pass a
            // direct message off as a channel; the name is one line, cut short.
            Text(channel.kindWord).font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
                .lineLimit(1).fixedSize()
                .accessibilityHidden(true)
            Text(channel.label).font(.harbor(.body)).foregroundStyle(Theme.textPrimary)
                .lineLimit(1).truncationMode(.middle)
                .accessibilityHidden(true)
            if channel.missing {
                Text("Not found").font(.harbor(.footnote, weight: .semibold)).foregroundStyle(Theme.textMuted)
                    .lineLimit(1).fixedSize()
                    .help("\(channel.label) no longer shows up. Harbor kept it and its messages; turn it off to remove it.")
                    .accessibilityHidden(true)
            }
            Spacer(minLength: 8)
            Toggle("\(channel.kindWord) \(channel.label)" + (channel.missing ? ", not found" : ""),
                   isOn: Binding(get: { chosen.contains(channel.id) }, set: { on in
                var next = apps.selected[platform] ?? []
                if on { next.insert(channel.id) } else { next.remove(channel.id) }
                apps.setSelected(platform, next)
            }))
            .toggleStyle(NotchSwitch())
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 4)
    }
}

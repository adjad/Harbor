import Foundation
import Observation
import Security
import SwiftUI

@MainActor @Observable
final class AppModel {
    enum MacStatus: Equatable {
        case notPaired
        case checking
        case connected(String)
        case backendDown(String)
        case problem(String)
    }

    // MARK: State

    var engine: EngineKind {
        didSet { defaults.set(engine.rawValue, forKey: Keys.engine) }
    }
    private(set) var conversations: [Conversation] = []
    var currentID: UUID?
    private(set) var isSending = false
    private(set) var statusText = ""
    var pendingApproval: ApprovalRequest?
    var pairingOffer: MacPairing?

    private(set) var pairing: MacPairing?
    private(set) var macStatus: MacStatus = .notPaired
    private(set) var activeTransport: ActiveMacTransport?
    var cloudSettings: CloudSettings {
        didSet { save(cloudSettings, key: Keys.cloud) }
    }
    private(set) var hasCloudKey: Bool
    let onDevice = OnDeviceModel()
    /// True on a fresh install until the person picks where Harbor runs.
    private(set) var showFirstRun: Bool
    /// A cloud host waiting for the person's yes before any Cloud chat is sent to it.
    var cloudConsentHost: String?
    /// Hosts the person has agreed to send Cloud chats to. Changing the base URL asks again,
    /// and Settings → Cloud can take a yes back.
    private(set) var cloudConsentHosts: Set<String>
    /// A pairing link opened while the first-run screen was up, held until that screen has gone
    /// so the pairing question can appear over the chat.
    @ObservationIgnored private var heldPairingOffer: MacPairing?

    private let defaults = UserDefaults.standard
    private let store: ConversationStore?
    private var macTransport: SmartMacTransport? {
        didSet { continuity.transport = macTransport }
    }
    /// The Mac's Brief, its waiting approval cards and voice notes, over the same link.
    let continuity = MacContinuityModel()
    private var turn: Task<Void, Never>?
    /// The message the running turn writes into, so a late approval result can leave a note on it.
    @ObservationIgnored private var activeAnswer: (conversation: UUID, message: UUID)?
    /// Approval cards shown this turn and not yet resolved, so a timeout or a failed answer is never silent.
    @ObservationIgnored private var openApprovals: Set<String> = []

    private enum Keys {
        static let engine = "engine"
        static let cloud = "cloud-settings"
        static let pairing = "mac-pairing"
        static let firstRunDone = "first-run-done"
        static let cloudConsent = "cloud-consent-hosts"
    }

    /// Persisted pairing fields; the gateway token and iCloud E2E key live strictly in the Keychain.
    private struct StoredPairing: Codable {
        var host: String?
        var ip: String?
        var port: Int
        var macName: String
        var lanIP: String?
        var lanHost: String?
        var tlsFingerprint: String?
        var bonjourName: String?
        var deviceId: String?
        var icloudContainer: String?
        var icloudMacId: String?
    }

    init() {
        store = try? ConversationStore.standard()
        let storedEngine = EngineKind(rawValue: UserDefaults.standard.string(forKey: Keys.engine) ?? "")
        var restored: MacPairing?
        if let stored = Self.load(StoredPairing.self, key: Keys.pairing), let token = Keychain.read(.macToken) {
            let icloudKey = Keychain.read(.macICloudKey)
            restored = MacPairing(
                host: stored.host,
                ip: stored.ip,
                port: stored.port,
                macName: stored.macName,
                token: token,
                lanIP: stored.lanIP,
                lanHost: stored.lanHost,
                tlsFingerprint: stored.tlsFingerprint,
                bonjourName: stored.bonjourName,
                deviceId: stored.deviceId,
                icloudKey: icloudKey,
                icloudContainer: stored.icloudContainer,
                icloudMacId: stored.icloudMacId
            )
        }
        // Never start in Mac mode with no Mac paired: pick what this iPhone can actually do.
        engine = storedEngine ?? (restored != nil ? .mac : Self.firstRunEngine)
        cloudSettings = Self.load(CloudSettings.self, key: Keys.cloud) ?? CloudSettings()
        cloudConsentHosts = Set(UserDefaults.standard.stringArray(forKey: Keys.cloudConsent) ?? [])
        hasCloudKey = Keychain.read(.cloudKey) != nil
        let saved = (store?.load() ?? []).sorted { $0.updatedAt > $1.updatedAt }
        conversations = saved
        showFirstRun = !UserDefaults.standard.bool(forKey: Keys.firstRunDone) && storedEngine == nil
            && restored == nil && saved.isEmpty
        if let restored {
            pairing = restored
            macTransport = SmartMacTransport(pairing: restored)
            macStatus = .checking
        }
        // Property observers don't run during init.
        continuity.transport = macTransport
    }

    /// The mode a fresh install starts in: on the iPhone when it can run Gemma, otherwise Cloud.
    static var firstRunEngine: EngineKind {
        OnDeviceModel.isSupportedHere && OnDeviceModelKind.gemma.fits(physicalMemory: OnDeviceModel.physicalMemory)
            ? .onDevice : .cloud
    }

    /// Whether chats are kept on this iPhone at all, and whether their folder is left out of
    /// iCloud and computer backups, so Settings says only what is true.
    var chatSaving: ChatSaving {
        guard let store else { return .off }
        return store.isExcludedFromBackup ? .savedOutOfBackups : .saved
    }

    enum ChatSaving { case off, saved, savedOutOfBackups }

    /// The first-run screen's choice. Cloud still asks before the first chat is sent.
    func finishFirstRun(choosing kind: EngineKind) {
        engine = kind
        defaults.set(true, forKey: Keys.firstRunDone)
        showFirstRun = false
        if kind == .mac { Task { await refreshMac() } }
    }

    var current: Conversation? {
        conversations.first { $0.id == currentID }
    }

    // MARK: Chat

    func newChat() {
        stop()
        currentID = nil
        pendingApproval = nil
    }

    func open(_ conversation: Conversation) {
        stop()
        currentID = conversation.id
        engine = conversation.engine
        pendingApproval = nil
    }

    func delete(_ ids: Set<UUID>) {
        if let currentID, ids.contains(currentID) { newChat() }
        conversations.removeAll { ids.contains($0.id) }
        persist()
    }

    /// Picking another engine mid-conversation starts a fresh chat: a Mac chat's history
    /// lives on the Mac and can't carry over to the phone or the cloud.
    func select(_ kind: EngineKind) {
        guard kind != engine else { return }
        if kind == .cloud, let host = cloudHostNeedingConsent {
            cloudConsentHost = host
            return
        }
        engine = kind
        if let current, current.engine != kind, !current.messages.isEmpty { newChat() }
        if kind == .mac { Task { await refreshMac() } }
    }

    var readiness: String? {
        switch engine {
        case .mac:
            switch macStatus {
            case .notPaired: return "Pair your Mac in Settings to use Harbor's full tools."
            case .backendDown(let name): return "Harbor isn't running on \(name)."
            case .problem(let message): return message
            case .checking, .connected: return nil
            }
        case .cloud:
            return hasCloudKey ? nil : "Add a cloud provider key in Settings."
        case .onDevice:
            if !OnDeviceModel.isSupportedHere { return OnDeviceError.unsupported.localizedDescription }
            return onDevice.installedDirectory == nil ? OnDeviceError.notInstalled.localizedDescription : nil
        }
    }

    /// Returns false when nothing was sent, so the composer keeps the draft (for instance
    /// while Harbor asks before the first Cloud chat goes to a provider).
    @discardableResult
    func send(_ raw: String) -> Bool {
        let prompt = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !prompt.isEmpty, !isSending else { return false }
        if engine == .cloud, let host = cloudHostNeedingConsent {
            cloudConsentHost = host
            return false
        }
        let engineImpl: any ChatEngine
        do { engineImpl = try makeEngine() } catch {
            appendExchange(prompt: prompt, failure: error.localizedDescription)
            return true
        }
        var conversation = current ?? Conversation(engine: engine, title: Conversation.title(from: prompt))
        if conversation.engine != engine { conversation = Conversation(engine: engine, title: Conversation.title(from: prompt)) }
        conversation.messages.append(ChatMessage(role: .user, text: prompt))
        let history = conversation.messages
        let answer = ChatMessage(role: .assistant, text: "")
        conversation.messages.append(answer)
        conversation.updatedAt = Date()
        upsert(conversation)
        currentID = conversation.id

        isSending = true
        statusText = ""
        activeAnswer = (conversation.id, answer.id)
        openApprovals = []
        let conversationID = conversation.id
        let transport = macTransport
        let stream = engineImpl.run(prompt: prompt, history: history, remoteSessionId: conversation.remoteSessionId)
        turn = Task { [weak self] in
            do {
                for try await event in stream {
                    self?.apply(event, conversation: conversationID, answer: answer.id)
                }
                if let transport, self?.macTransport === transport {
                    self?.activeTransport = await transport.activeTransport()
                }
            } catch {
                self?.update(conversationID, answer.id) { $0.failure = error.localizedDescription }
                // Only about the pairing this turn used, not one made or removed since.
                if error as? GatewayError == .unauthorized, self?.macTransport === transport {
                    self?.macStatus = .problem(error.localizedDescription)
                }
            }
            self?.finishTurn(conversationID, answer.id)
        }
        return true
    }

    func stop() {
        turn?.cancel()
        turn = nil
    }

    func answer(_ request: ApprovalRequest, approved: Bool, scope: ApprovalScope = .once) {
        pendingApproval = nil
        guard let macTransport else { return }
        Task {
            do {
                try await macTransport.approve(request, approved: approved, scope: scope)
                openApprovals.remove(request.id)
            } catch GatewayError.requestEnded {
                // Resolved elsewhere or timed out: there is nothing left to answer.
                openApprovals.remove(request.id)
                note("That request already ended")
            } catch {
                let reason = "Couldn't send your answer to the Mac: \(error.localizedDescription)"
                if isSending, pendingApproval == nil, openApprovals.contains(request.id) {
                    // The Mac is still waiting, so put the card back and let the user try again.
                    pendingApproval = request
                    statusText = reason
                } else {
                    note(reason)
                }
            }
        }
    }

    /// A line under the running (or just-finished) answer that stays after the status line clears.
    private func note(_ line: String) {
        guard let activeAnswer else { statusText = line; return }
        update(activeAnswer.conversation, activeAnswer.message) { message in
            if message.activity.last != line { message.activity.append(line) }
        }
    }

    private func makeEngine() throws -> any ChatEngine {
        switch engine {
        case .mac:
            guard let macTransport else { throw GatewayError.unreachable }
            return MacEngine(transport: macTransport)
        case .cloud:
            guard let key = Keychain.read(.cloudKey) else { throw CloudSettings.Problem.missingKey }
            _ = try cloudSettings.completionsURL()
            // Never send a Cloud chat to a host the person hasn't agreed to.
            if let host = cloudHostNeedingConsent { throw CloudConsentError.notAllowed(host) }
            return CloudEngine(client: CloudClient(settings: cloudSettings, apiKey: key))
        case .onDevice:
            guard OnDeviceModel.isSupportedHere else { throw OnDeviceError.unsupported }
            guard let directory = onDevice.installedDirectory else { throw OnDeviceError.notInstalled }
            return OnDeviceEngine(modelDirectory: directory)
        }
    }

    private func apply(_ event: ChatEvent, conversation id: UUID, answer: UUID) {
        switch event {
        case .session(let sid):
            guard let index = conversations.firstIndex(where: { $0.id == id }) else { return }
            conversations[index].remoteSessionId = sid
        case .status(let text):
            statusText = text
        case .delta(let text):
            statusText = ""
            update(id, answer) { $0.text += text }
        case .replace(let text):
            statusText = ""
            update(id, answer) { $0.text = text }
        case .clear:
            update(id, answer) { $0.text = "" }
        case .activity(let line):
            update(id, answer) { if $0.activity.last != line { $0.activity.append(line) } }
        case .approval(let request):
            openApprovals.insert(request.id)
            pendingApproval = request
        case .approvalExpired(let actionID):
            let wasShown = openApprovals.remove(actionID) != nil
            if pendingApproval?.id == actionID { pendingApproval = nil }
            // The card may already be gone (answered while the answer was still in flight).
            if wasShown { update(id, answer) { $0.activity.append("Approval timed out, so nothing was done") } }
        case .failed(let message):
            update(id, answer) { $0.failure = message }
        case .done:
            break
        }
    }

    private func finishTurn(_ id: UUID, _ answer: UUID) {
        isSending = false
        statusText = ""
        pendingApproval = nil
        turn = nil
        openApprovals = []
        activeAnswer = nil
        update(id, answer) { message in
            if message.text.isEmpty && message.failure == nil { message.failure = "Stopped." }
        }
        persist()
    }

    private func appendExchange(prompt: String, failure: String) {
        var conversation = current?.engine == engine ? current! : Conversation(engine: engine, title: Conversation.title(from: prompt))
        conversation.messages.append(ChatMessage(role: .user, text: prompt))
        conversation.messages.append(ChatMessage(role: .assistant, text: "", failure: failure))
        conversation.updatedAt = Date()
        upsert(conversation)
        currentID = conversation.id
        persist()
    }

    private func update(_ conversationID: UUID, _ messageID: UUID, _ change: (inout ChatMessage) -> Void) {
        guard let c = conversations.firstIndex(where: { $0.id == conversationID }),
              let m = conversations[c].messages.firstIndex(where: { $0.id == messageID }) else { return }
        change(&conversations[c].messages[m])
    }

    private func upsert(_ conversation: Conversation) {
        conversations.removeAll { $0.id == conversation.id }
        conversations.insert(conversation, at: 0)
    }

    private func persist() {
        try? store?.save(conversations)
    }

    // MARK: Mac

    /// Asks before pairing; never pairs on its own. A link opened during first run (scanning the
    /// Mac's code with Camera on a fresh install) is a choice of Mac mode, so it ends first run and
    /// the question is held until that screen has gone (`showHeldPairingOffer`): an alert asked
    /// for while the screen is still coming up or going away may never appear.
    func offerPairing(from text: String) throws {
        let offer = try MacPairing.parse(text)
        guard showFirstRun else { pairingOffer = offer; return }
        heldPairingOffer = offer
        finishFirstRun(choosing: .mac)
    }

    /// Called when the first-run screen has gone. Shows a held pairing question; true if it did.
    func showHeldPairingOffer() -> Bool {
        guard let offer = heldPairingOffer else { return false }
        heldPairingOffer = nil
        pairingOffer = offer
        return true
    }

    func confirmPairing() {
        guard let offer = pairingOffer else { return }
        pairingOffer = nil
        let status = Keychain.write(offer.token, for: .macToken)
        guard status == errSecSuccess else {
            // -34018 (missing entitlement) means an unsigned build; sign it, even ad hoc.
            macStatus = .problem("Couldn't save the pairing in the Keychain (error \(status)).")
            return
        }
        if let icloudKey = offer.icloudKey {
            let ckStatus = Keychain.write(icloudKey, for: .macICloudKey)
            guard ckStatus == errSecSuccess else {
                macStatus = .problem("Couldn't save the iCloud encryption key in the Keychain (error \(ckStatus)).")
                return
            }
        } else {
            Keychain.delete(.macICloudKey)
        }
        save(
            StoredPairing(
                host: offer.host,
                ip: offer.ip,
                port: offer.port,
                macName: offer.macName,
                lanIP: offer.lanIP,
                lanHost: offer.lanHost,
                tlsFingerprint: offer.tlsFingerprint,
                bonjourName: offer.bonjourName,
                deviceId: offer.deviceId,
                icloudContainer: offer.icloudContainer,
                icloudMacId: offer.icloudMacId
            ),
            key: Keys.pairing
        )
        pairing = offer
        activeTransport = nil
        macTransport = SmartMacTransport(pairing: offer)
        engine = .mac
        Task { await refreshMac() }
    }

    func unpair() {
        Keychain.delete(.macToken)
        Keychain.delete(.macICloudKey)
        defaults.removeObject(forKey: Keys.pairing)
        pairing = nil
        macTransport = nil
        activeTransport = nil
        macStatus = .notPaired
    }

    var gateway: GatewayClient? { macTransport?.gateway }

    func refreshMac() async {
        guard let transport = macTransport else { macStatus = .notPaired; activeTransport = nil; return }
        macStatus = .checking
        do {
            let (hello, active) = try await transport.hello()
            // Unpaired or paired again while this check ran: its answer is about a pairing that's gone.
            guard macTransport === transport else { return }
            activeTransport = active
            macStatus = hello.backend.reachable ? .connected(hello.macName) : .backendDown(hello.macName)
        } catch {
            guard macTransport === transport else { return }
            activeTransport = nil
            macStatus = .problem(error.localizedDescription)
        }
    }

    // MARK: Cloud

    /// The configured host, when the person hasn't yet agreed to send Cloud chats there.
    var cloudHostNeedingConsent: String? {
        guard let host = cloudSettings.host, !cloudConsentHosts.contains(host) else { return nil }
        return host
    }

    /// The person's yes to the prompt for `host`; switches to Cloud if that's what they were doing.
    func allowCloud(_ host: String?) {
        cloudConsentHost = nil
        guard let host else { return }
        cloudConsentHosts.insert(host)
        defaults.set(cloudConsentHosts.sorted(), forKey: Keys.cloudConsent)
        if engine != .cloud, host == cloudSettings.host { select(.cloud) }
    }

    /// Takes back the yes for `host`: nothing more goes there until the person agrees again.
    /// If Cloud chats were going there, a running answer stops and Harbor leaves Cloud mode.
    func withdrawCloudConsent(_ host: String) {
        cloudConsentHosts.remove(host)
        defaults.set(cloudConsentHosts.sorted(), forKey: Keys.cloudConsent)
        guard engine == .cloud, host == cloudSettings.host else { return }
        stop()
        // A mode that's ready if there is one: a model on this iPhone, then a paired Mac.
        let modelHere = OnDeviceModel.isSupportedHere && onDevice.installedDirectory != nil
        if modelHere || (pairing == nil && OnDeviceModel.isSupportedHere) {
            select(.onDevice)
        } else {
            select(.mac)
        }
    }

    func saveCloudKey(_ key: String) {
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            Keychain.delete(.cloudKey)
        } else {
            _ = Keychain.write(trimmed, for: .cloudKey)
        }
        hasCloudKey = Keychain.read(.cloudKey) != nil
    }

    /// A one-line round trip, so Settings can say whether the provider, model and key work.
    func testCloud() async -> String {
        guard let key = Keychain.read(.cloudKey) else { return CloudSettings.Problem.missingKey.localizedDescription }
        let client = CloudClient(settings: cloudSettings, apiKey: key)
        var reply = ""
        do {
            for try await event in client.stream(messages: [["role": "user", "content": "Reply with just: OK"]]) {
                if case .delta(let text) = event { reply += text }
            }
            return reply.isEmpty ? "Connected, but the model sent an empty reply." : "Connected. \(cloudSettings.model) replied."
        } catch {
            return error.localizedDescription
        }
    }

    // MARK: Lifecycle

    /// iOS forbids GPU work in the background, so an on-device turn stops when the app leaves.
    func didEnterBackground() {
        if engine == .onDevice { stop() }
    }

    func didReceiveMemoryWarning() {
        #if canImport(HarborLing)
        guard !isSending else { return }
        Task { await OnDeviceHost.shared.unload() }
        #endif
    }

    enum CloudConsentError: Error, LocalizedError {
        case notAllowed(String)

        var errorDescription: String? {
            switch self {
            case .notAllowed(let host): "Harbor hasn't been allowed to send Cloud chats to \(host). Nothing was sent."
            }
        }
    }

    // MARK: Defaults helpers

    private func save<T: Encodable>(_ value: T, key: String) {
        if let data = try? JSONEncoder().encode(value) { defaults.set(data, forKey: key) }
    }

    private static func load<T: Decodable>(_ type: T.Type, key: String) -> T? {
        UserDefaults.standard.data(forKey: key).flatMap { try? JSONDecoder().decode(type, from: $0) }
    }
}

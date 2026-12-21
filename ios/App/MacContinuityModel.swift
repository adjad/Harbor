import AVFoundation
import Foundation
import Observation
import UIKit
import UserNotifications

/// The Mac's Brief, its waiting approval cards and voice notes, over whichever link to the Mac
/// is up (direct Wi-Fi/Tailscale first, the iCloud relay when away). No push service: while
/// Harbor is open it checks for new cards about every 30 seconds and, if the person opted in,
/// posts a local notification naming only the tool.
@MainActor @Observable
final class MacContinuityModel {
    enum BriefState: Equatable {
        case idle
        case loading
        case loaded
        /// The Mac answered: nothing composed yet today.
        case empty
        /// Couldn't reach the Mac; `brief` may still hold the last one seen.
        case offline(String)
    }

    enum Tab: Hashable { case chat, brief, approvals }

    // MARK: State

    var selectedTab: Tab = .chat
    private(set) var brief: BriefDigest?
    private(set) var briefState: BriefState = .idle
    private(set) var approvals: [PendingApproval] = []
    private(set) var approvalsLoaded = false
    private(set) var approvalsError: String?
    /// Cards whose answer is on its way to the Mac.
    private(set) var answering: Set<String> = []
    /// A failed answer, by card id, shown on that card.
    private(set) var answerErrors: [String: String] = [:]
    private(set) var notifyApprovals: Bool
    /// Set when turning notifications on was refused in iOS Settings.
    private(set) var notificationProblem: String?

    @ObservationIgnored var transport: SmartMacTransport? {
        didSet {
            guard transport !== oldValue else { return }
            brief = nil
            briefState = .idle
            approvals = []
            approvalsLoaded = false
            approvalsError = nil
            seenCards = []
            if transport == nil { stopPolling() } else if isActive { startPolling() }
        }
    }
    var isPaired: Bool { transport != nil }

    @ObservationIgnored private var seenCards: Set<String> = []
    @ObservationIgnored private var poller: Task<Void, Never>?
    @ObservationIgnored private var isActive = false
    @ObservationIgnored private var refreshingApprovals = false
    private let defaults = UserDefaults.standard
    private static let notifyKey = "notify-mac-approvals"
    static let pollInterval: Duration = .seconds(30)

    init() {
        notifyApprovals = UserDefaults.standard.bool(forKey: Self.notifyKey)
    }

    // MARK: Brief

    func refreshBrief() async {
        guard let transport else { briefState = .idle; return }
        if brief == nil { briefState = .loading }
        do {
            let today = BriefDigest.dayString(for: Date())
            let latest = try await transport.brief(day: today)
            guard transport === self.transport else { return }
            brief = latest
            briefState = latest == nil ? .empty : .loaded
        } catch is CancellationError {
            return
        } catch {
            guard transport === self.transport else { return }
            briefState = .offline(error.localizedDescription)
        }
    }

    // MARK: Approvals

    func refreshApprovals() async {
        guard let transport, !refreshingApprovals else { return }
        refreshingApprovals = true
        defer { refreshingApprovals = false }
        do {
            let cards = try await transport.pendingApprovals()
            guard transport === self.transport else { return }
            let ids = Set(cards.map(\.id))
            approvals = cards.filter { !answering.contains($0.id) }
            approvalsLoaded = true
            approvalsError = nil
            answerErrors = answerErrors.filter { ids.contains($0.key) }
            notifyAboutNew(cards)
        } catch is CancellationError {
            return
        } catch {
            guard transport === self.transport else { return }
            approvalsError = error.localizedDescription
        }
    }

    /// One tap, once only. The card goes as soon as it is answered (or found already ended).
    func answer(_ card: PendingApproval, approved: Bool) {
        guard let transport, !answering.contains(card.id) else { return }
        answering.insert(card.id)
        answerErrors[card.id] = nil
        Task {
            defer { answering.remove(card.id) }
            do {
                try await transport.decide(requestId: card.requestId, actionId: card.actionId, approved: approved)
                remove(card)
            } catch GatewayError.requestEnded {
                // Answered on the Mac, or it timed out: nothing left to answer.
                remove(card)
            } catch {
                answerErrors[card.id] = "Couldn't send your answer: \(error.localizedDescription)"
                return
            }
            await refreshApprovals()
        }
    }

    private func remove(_ card: PendingApproval) {
        approvals.removeAll { $0.id == card.id }
        UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: [card.id])
    }

    // MARK: Voice note

    /// Sends the clip and returns the transcript the Mac added to today's Day.
    func sendVoiceNote(_ wav: Data) async throws -> String {
        guard let transport else { throw GatewayError.unreachable }
        return try await transport.sendVoiceNote(wav: wav)
    }

    // MARK: Notifications (local only, no push)

    /// Turning it on asks iOS for permission the first time; nothing is asked while it is off.
    func setNotifyApprovals(_ on: Bool) async {
        notificationProblem = nil
        guard on else {
            notifyApprovals = false
            defaults.set(false, forKey: Self.notifyKey)
            return
        }
        let center = UNUserNotificationCenter.current()
        let granted = (try? await center.requestAuthorization(options: [.alert, .sound, .badge])) ?? false
        notifyApprovals = granted
        defaults.set(granted, forKey: Self.notifyKey)
        if granted {
            // Cards already waiting are on screen in Approvals; only new ones notify.
            seenCards.formUnion(approvals.map(\.id))
            if isActive { startPolling() }
        } else {
            notificationProblem = "Notifications are off for Harbor. Turn them on in the iPhone Settings app."
        }
    }

    private func notifyAboutNew(_ cards: [PendingApproval]) {
        let fresh = MacContinuity.newCards(cards, seen: seenCards)
        // Keep only ids that can still come back, so the set never grows without bound.
        seenCards = seenCards.intersection(cards.map(\.id)).union(fresh.map(\.id))
        guard notifyApprovals, !fresh.isEmpty else { return }
        // Someone looking at the Approvals list already sees the new card.
        if selectedTab == .approvals, UIApplication.shared.applicationState == .active { return }
        let center = UNUserNotificationCenter.current()
        for card in fresh {
            let content = UNMutableNotificationContent()
            content.title = "Harbor needs your OK"
            // Lock-screen privacy: the tool's name only, never the preview or reason.
            content.body = card.notificationBody
            content.sound = .default
            content.threadIdentifier = "harbor-approvals"
            center.add(UNNotificationRequest(identifier: card.id, content: content, trigger: nil))
        }
    }

    // MARK: Lifecycle

    func didBecomeActive() {
        isActive = true
        guard isPaired else { return }
        startPolling()
    }

    func didEnterBackground() {
        isActive = false
        stopPolling()
    }

    /// Checks right away, then about every 30 seconds while Harbor is open.
    private func startPolling() {
        poller?.cancel()
        poller = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refreshApprovals()
                try? await Task.sleep(for: Self.pollInterval)
            }
        }
    }

    private func stopPolling() {
        poller?.cancel()
        poller = nil
    }
}

/// Shows approval notifications while Harbor is open, and opens Approvals when one is tapped.
final class ApprovalNotificationDelegate: NSObject, UNUserNotificationCenterDelegate, Sendable {
    static let shared = ApprovalNotificationDelegate()
    /// Called on the main actor when a notification is tapped.
    nonisolated(unsafe) var onOpen: (@MainActor () -> Void)?

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification)
        async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let open = onOpen
        await MainActor.run { open?() }
    }
}

/// Records one voice note as 16 kHz mono 16-bit linear PCM WAV, at most 30 seconds, into a
/// temporary file that is deleted as soon as the clip is read or the note is cancelled.
@MainActor @Observable
final class VoiceNoteRecorder {
    enum State: Equatable {
        case idle
        case recording
        case finished
        case failed(String)
    }

    private(set) var state: State = .idle
    private(set) var elapsed: TimeInterval = 0
    static let maxSeconds = MacContinuity.voiceNoteMaxSeconds

    @ObservationIgnored private var recorder: AVAudioRecorder?
    @ObservationIgnored private var fileURL: URL?
    @ObservationIgnored private var ticker: Task<Void, Never>?
    @ObservationIgnored private var startedAt: Date?

    func start() async {
        guard state != .recording else { return }
        discard()
        guard await AVAudioApplication.requestRecordPermission() else {
            state = .failed("Harbor needs the microphone for voice notes. Turn it on in the iPhone Settings app under Harbor.")
            return
        }
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("harbor-voice-\(UUID().uuidString).wav")
        let settings: [String: Any] = [
            AVFormatIDKey: Int(kAudioFormatLinearPCM),
            AVSampleRateKey: Double(MacContinuity.voiceNoteSampleRate),
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsFloatKey: false,
            AVLinearPCMIsBigEndianKey: false,
            AVLinearPCMIsNonInterleaved: false,
        ]
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.record, mode: .spokenAudio)
            try session.setActive(true)
            let recorder = try AVAudioRecorder(url: url, settings: settings)
            fileURL = url
            guard recorder.record(forDuration: Self.maxSeconds) else {
                throw CocoaError(.fileWriteUnknown)
            }
            self.recorder = recorder
            startedAt = Date()
            elapsed = 0
            state = .recording
            ticker = Task { [weak self] in
                while !Task.isCancelled {
                    try? await Task.sleep(for: .milliseconds(200))
                    guard let self, let startedAt = self.startedAt else { return }
                    self.elapsed = min(Date().timeIntervalSince(startedAt), Self.maxSeconds)
                    // Stops on its own at 30 seconds.
                    if self.elapsed >= Self.maxSeconds || self.recorder?.isRecording == false {
                        self.stop()
                        return
                    }
                }
            }
        } catch {
            discard()
            state = .failed("Couldn't start recording. Try again.")
        }
    }

    func stop() {
        guard state == .recording else { return }
        ticker?.cancel()
        ticker = nil
        recorder?.stop()
        recorder = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        state = .finished
    }

    /// The finished clip's bytes. The file is deleted right after it is read.
    func takeClip() -> Data? {
        guard state == .finished, let fileURL else { return nil }
        let data = try? Data(contentsOf: fileURL)
        discard()
        return data
    }

    /// Stops any recording and deletes the temporary file.
    func discard() {
        ticker?.cancel()
        ticker = nil
        recorder?.stop()
        recorder?.deleteRecording()
        recorder = nil
        if let fileURL { try? FileManager.default.removeItem(at: fileURL) }
        fileURL = nil
        startedAt = nil
        elapsed = 0
        if state == .recording { try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation) }
        state = .idle
    }
}

import AppKit
import Foundation

/// App control's link to the backend (docs/plans/2026-12-18-app-control.md).
///
/// Three events arrive on the assistant event stream (OverlayModel hands them
/// here), each with an `action_id` that is answered exactly once through
/// `POST /assistant/action_result`, also on error, and within 20 s whatever
/// happens:
/// - `screen_snapshot` {action_id, task_id, max_nodes} → the snapshot (ScreenTree);
/// - `screen_act` {action_id, task_id, kind, …, observe, max_nodes} → the result
///   (ScreenActor), with the snapshot after settling when `observe` is true;
/// - `screen_end` {action_id, task_id} → {ok: true}: the task's element numbers
///   are forgotten, anything switched on is switched off, the highlight hides.
///
/// A task begins with the first event carrying a new `task_id`; a new one ends
/// the old one (one task at a time), and a task that sees no event for 120 s is
/// ended here. All the work runs on one serial queue, off the main thread.
/// Nothing happens unless the person switched app control on (`isEnabled`).
enum ScreenBridge {
    /// The one setting: app control is off until the person turns it on.
    static let enabledKey = "HarborAppControlEnabled"

    /// Whether app control is on. The only place the setting is read.
    static func isEnabled() -> Bool {
        UserDefaults.standard.bool(forKey: enabledKey)
    }

    private static let queue = DispatchQueue(label: "harbor.screen", qos: .userInitiated)

    // Confined to `queue`.
    private static var task: ScreenTaskState?
    private static var idleTimer: DispatchSourceTimer?
    /// Tasks already ended here (newest last, bounded): a late event for one
    /// is refused rather than starting it again with fresh element numbers.
    private static var endedTasks: [String] = []

    /// Action ids already taken, for every app control event: a re-delivered
    /// event (a replayed stream, a second subscription) is neither performed
    /// nor answered twice. Guarded by `seenLock`; receive runs on the main thread.
    private static let seenLock = NSLock()
    private static var seenOrder: [String] = []
    private static var seen: Set<String> = []

    private static func firstSight(_ actionID: String) -> Bool {
        seenLock.lock()
        defer { seenLock.unlock() }
        guard seen.insert(actionID).inserted else { return false }
        seenOrder.append(actionID)
        if seenOrder.count > 500 { seen.remove(seenOrder.removeFirst()) }
        return true
    }

    /// Ends the task when the person switches app control off, without waiting
    /// for the next event. Installed on first use.
    private static let flagObserver: NSObjectProtocol = NotificationCenter.default.addObserver(
        forName: UserDefaults.didChangeNotification, object: nil, queue: nil) { _ in
        guard !ScreenBridge.isEnabled() else { return }
        ScreenBridge.queue.async { ScreenBridge.endTask() }
    }

    /// Switches AXManualAccessibility back off if Harbor quits mid-task. It
    /// runs on the main thread and never waits on the queue (which may be
    /// waiting on the main thread itself).
    private static let terminateObserver: NSObjectProtocol = NotificationCenter.default.addObserver(
        forName: NSApplication.willTerminateNotification, object: nil, queue: nil) { _ in
        ScreenTree.restoreAllForTermination()
    }

    /// Hands one backend event to app control. Returns at once; the answer is posted later.
    static func receive(_ type: String, _ payload: [String: Any]) {
        _ = flagObserver
        _ = terminateObserver
        ScreenActor.installInputMonitor()
        ScreenFrontTracker.install()  // already done at launch; a second call does nothing
        let actionID = payload["action_id"] as? String ?? ""
        guard !actionID.isEmpty else { return }
        guard firstSight(actionID) else {
            NSLog("%@", "Harbor app control: ignored a repeat of \(type) action \(actionID)")
            return
        }
        let answer = Answer(actionID: actionID)
        guard isEnabled() else {
            queue.async { endTask() }
            answer.send(ScreenLogic.failure(ScreenLogic.errFailed, "off"))
            return
        }
        let taskID = payload["task_id"] as? String ?? ""
        guard !taskID.isEmpty else {
            answer.send(ScreenLogic.failure(ScreenLogic.errFailed, "The request named no task."))
            return
        }
        let act = ScreenActRequest(payload)
        let maxNodes = ScreenActRequest.int(payload["max_nodes"])
        DispatchQueue.global(qos: .utility).asyncAfter(deadline: .now() + ScreenLogic.eventCeiling) {
            answer.send(ScreenLogic.failure(ScreenLogic.errTimeout, "The app took too long to answer."))
        }
        queue.async {
            // Checked again here: the switch may have gone off while this waited.
            guard isEnabled() else {
                endTask()
                answer.send(ScreenLogic.failure(ScreenLogic.errFailed, "off"))
                return
            }
            // Already answered (the ceiling passed while earlier work ran):
            // nothing is read or done for it any more.
            guard !answer.isSent else { return }
            if type == "screen_end" {
                if task?.taskID == taskID { endTask() }
                answer.send(["ok": true])
                return
            }
            guard task?.taskID == taskID || !endedTasks.contains(taskID) else {
                answer.send(ScreenLogic.failure(ScreenLogic.errFailed, "That app control task has ended."))
                return
            }
            let result: [String: Any]
            let state: ScreenTaskState
            switch type {
            case "screen_snapshot":
                state = begin(taskID)
                result = ScreenTree.snapshot(state: state, maxNodes: maxNodes)
            case "screen_act":
                state = begin(taskID)
                result = ScreenActor.perform(act, state: state)
            default:
                answer.send(ScreenLogic.failure(ScreenLogic.errFailed, "Unknown app control event."))
                return
            }
            if answer.send(result) {
                state.lastAnswerAt = ProcessInfo.processInfo.systemUptime
            } else {
                // A snapshot the backend never received is not one it judged by.
                state.keyTarget = nil
                state.snapshotPID = nil
                state.acceptedPIDs = []
            }
        }
    }

    /// The task for `taskID`, starting it (and ending any other) when it is new.
    private static func begin(_ taskID: String) -> ScreenTaskState {
        if let current = task, current.taskID == taskID {
            current.lastEvent = Date()
            armIdleTimer()
            return current
        }
        endTask()
        let state = ScreenTaskState(taskID: taskID)
        task = state
        armIdleTimer()
        return state
    }

    private static func armIdleTimer() {
        idleTimer?.cancel()
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + ScreenLogic.idleTimeout)
        timer.setEventHandler {
            guard let current = task, Date().timeIntervalSince(current.lastEvent) >= ScreenLogic.idleTimeout - 1 else { return }
            endTask()
        }
        idleTimer = timer
        timer.resume()
    }

    /// Ends the current task: switches back off what it switched on, forgets
    /// its numbers and hides the highlight.
    private static func endTask() {
        idleTimer?.cancel()
        idleTimer = nil
        guard let current = task else { return }
        task = nil
        endedTasks.append(current.taskID)
        if endedTasks.count > 50 { endedTasks.removeFirst() }
        ScreenTree.restore(current)
        Task { @MainActor in ScreenHighlight.hide() }
    }

    /// One event's answer, sent once: the first of the work's result and the
    /// 20 s ceiling wins.
    private final class Answer: @unchecked Sendable {
        private let lock = NSLock()
        private var sent = false
        let actionID: String

        init(actionID: String) { self.actionID = actionID }

        var isSent: Bool {
            lock.lock()
            defer { lock.unlock() }
            return sent
        }

        /// Posts `result` unless an answer went already; whether this one went.
        @discardableResult
        func send(_ result: [String: Any]) -> Bool {
            lock.lock()
            if sent { lock.unlock(); return false }
            sent = true
            lock.unlock()
            ScreenBridge.post(actionID: actionID, result: result)
            return true
        }
    }

    /// Posts a result as WhatsAppSender and OutboundSender do: checked and
    /// retried, keyed by action_id. `error` is present only when `ok` is false.
    private static func post(actionID: String, result: [String: Any]) {
        var payload = result
        payload["action_id"] = actionID
        if payload["ok"] as? Bool == true { payload.removeValue(forKey: "error") }
        guard JSONSerialization.isValidJSONObject(payload),
              let body = try? JSONSerialization.data(withJSONObject: payload) else {
            NSLog("%@", "Harbor app control: a result couldn't be encoded")
            return
        }
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/action_result"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = body
        req.timeoutInterval = 10
        let request = req
        Task.detached(priority: .userInitiated) {
            let delivered = await ResultPost.deliver {
                let (_, response) = try await URLSession.shared.data(for: request)
                return (response as? HTTPURLResponse)?.statusCode ?? 0
            }
            if !delivered { NSLog("%@", "Harbor app control: the result for an action couldn't be posted") }
        }
    }
}

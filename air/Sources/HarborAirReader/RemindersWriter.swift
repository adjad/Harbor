import Foundation
import EventKit

// Creates EKReminders for the to-dos the periodic runs extract.
//
// This is the piece that makes the whole architecture cheap: an EKReminder
// written here syncs through iCloud to the Pro *and* the user's iPhone for
// free. There is deliberately NO custom to-do sync protocol between the
// machines — only the text summaries travel over the network, because they
// have nowhere else to live.
//
// Ported from the Pro's RemindersWriter, reduced to create-only. The Pro also
// reads reminders back to feed its commitment store; that job stays on the Pro,
// and duplicating it here would mean two machines writing the same store.
final class RemindersWriter {
    private let store = EKEventStore()
    private var timer: Timer?
    // Main queue only. The menu's "Write Pending Reminders" can fire while a
    // timer drain is still between its GET and its ack, and both would see
    // the same rows.
    private var draining = false
    // "<queue id>|<title>" for rows saved into Reminders but not yet acked,
    // persisted so a failed ack, a service restart or a quit between the save
    // and the ack can't save the same row again. The title guards against a
    // reset queue reusing an id.
    private static let createdKey = "createdUnackedReminders"

    // No pre-macOS-14 fallback: this package targets macOS 14+, and the Air is
    // on a far newer OS than that. The Pro's copy still carries the old
    // `requestAccess(to:)` branch, which is dead code here.
    func requestAccess(_ done: @escaping (Bool) -> Void) {
        store.requestFullAccessToReminders { granted, _ in done(granted) }
    }

    var isAuthorized: Bool {
        EKEventStore.authorizationStatus(for: .reminder) == .fullAccess
    }

    func start() {
        requestAccess { granted in
            if !granted {
                NSLog("[HarborAirReader] Reminders access NOT granted — to-dos will queue unwritten")
            }
        }
        // Polls a durable queue rather than subscribing to a push stream. The
        // Pro uses SSE for this, which has to handle reconnects and missed
        // events; here a to-do can perfectly well wait 30 seconds, and if this
        // app is down or unauthorized the queue simply doesn't drain — nothing
        // is lost, and it drains on its own once the grant arrives.
        DispatchQueue.main.async { [weak self] in
            self?.timer = Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { _ in
                self?.drain()
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in self?.drain() }
    }

    func drain() {
        guard isAuthorized, !draining else { return }
        draining = true
        Config.get("reminders/pending") { [weak self] json in
            let list = json?["reminders"] as? [[String: Any]] ?? []
            DispatchQueue.main.async { self?.deliver(list) }
        }
    }

    // The queue re-serves every unacked row (it has no lease), so delivery is
    // made idempotent here: a row already saved is acked again, never saved
    // again, and is forgotten only once its ack succeeds.
    private func deliver(_ list: [[String: Any]]) {
        let defaults = UserDefaults.standard
        var saved = defaults.stringArray(forKey: RemindersWriter.createdKey) ?? []
        var ack: [Int] = []
        var keys: [String] = []
        for item in list {
            guard let id = item["id"] as? Int,
                  let title = item["title"] as? String else { continue }
            let key = "\(id)|\(title)"
            if !saved.contains(key) {
                let due = item["due_ts"] as? Double
                // Ack ONLY what actually saved. An unsaved row stays queued and
                // is retried next poll.
                guard self.create(title: title, dueTs: due) else { continue }
                saved.append(key)
                if saved.count > 200 { saved.removeFirst(saved.count - 200) }
                defaults.set(saved, forKey: RemindersWriter.createdKey)
            }
            ack.append(id)
            keys.append(key)
        }
        guard !ack.isEmpty else { draining = false; return }
        Config.post("reminders/ack", body: ["ids": ack]) { [weak self] ok in
            DispatchQueue.main.async {
                if ok {
                    let left = (UserDefaults.standard.stringArray(forKey: RemindersWriter.createdKey) ?? [])
                        .filter { !keys.contains($0) }
                    UserDefaults.standard.set(left, forKey: RemindersWriter.createdKey)
                }
                self?.draining = false
            }
        }
        NSLog("[HarborAirReader] delivered \(ack.count) reminder(s)")
    }

    @discardableResult
    func create(title: String, dueTs: Double?) -> Bool {
        guard isAuthorized, let list = store.defaultCalendarForNewReminders() else { return false }
        let r = EKReminder(eventStore: store)
        r.title = title
        r.calendar = list
        if let dueTs {
            let due = Date(timeIntervalSince1970: dueTs)
            r.dueDateComponents = Calendar.current.dateComponents(
                [.year, .month, .day, .hour, .minute], from: due)
            // A concrete alarm, so Reminders actually notifies at the due time
            // rather than only showing up in a list.
            r.addAlarm(EKAlarm(absoluteDate: due))
        }
        do {
            try store.save(r, commit: true)
            return true
        } catch {
            NSLog("[HarborAirReader] failed to save reminder '\(title)': \(error.localizedDescription)")
            return false
        }
    }
}

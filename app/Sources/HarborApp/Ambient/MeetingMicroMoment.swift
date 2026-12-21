import Foundation
import SwiftUI

/// Event-driven pre-meeting notch micro-moment (0–5 minutes before start).
/// Deliberately does NOT spawn a 1 Hz polling timer; refreshed on calendar sync / wake events.
@MainActor
final class MeetingMicroMomentModel: ObservableObject {
    struct Moment: Equatable, Identifiable {
        let id: String
        let title: String
        let startsInSeconds: Int
        let attendees: [String]
        let prepBullets: [String]
    }

    @Published private(set) var current: Moment?

    func refresh() async {
        let url = HarborClient.baseURL.appendingPathComponent("ambient/meeting-moment")
        var req = URLRequest(url: url)
        req.timeoutInterval = 5
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return }

        guard let m = obj["moment"] as? [String: Any],
              let id = m["event_id"] as? String,
              let title = m["title"] as? String
        else {
            current = nil
            return
        }
        current = Moment(
            id: id,
            title: title,
            startsInSeconds: m["starts_in_seconds"] as? Int ?? 0,
            attendees: m["attendees"] as? [String] ?? [],
            prepBullets: m["prep_bullets"] as? [String] ?? []
        )
    }

    func dismissCurrent() async {
        guard let id = current?.id else { return }
        current = nil
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("ambient/meeting-moment/dismiss"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["event_id": id])
        _ = try? await URLSession.shared.data(for: req)
    }
}

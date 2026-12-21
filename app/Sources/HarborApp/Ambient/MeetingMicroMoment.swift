import Foundation
import SwiftUI

/// Event-driven pre-meeting notch micro-moment (0–5 minutes before start).
/// Deliberately does NOT spawn a 1 Hz polling timer; refreshed on Brief show / wake events.
@MainActor
final class MeetingMicroMomentModel: ObservableObject {
    struct Moment: Equatable, Identifiable {
        let id: String
        let title: String
        let startsInSeconds: Int
        let attendees: [String]
        let prepBullets: [String]

        var countdownLabel: String {
            if startsInSeconds <= 30 { return "Starting now" }
            let mins = max(1, (startsInSeconds + 30) / 60)
            return mins == 1 ? "In 1 min" : "In \(mins) min"
        }
    }

    static let shared = MeetingMicroMomentModel()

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

/// Compact pre-meeting card mounted at the top of the Brief notch view.
struct MeetingMicroMomentBanner: View {
    let moment: MeetingMicroMomentModel.Moment
    let onStartMeet: () -> Void
    let onDismiss: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(moment.countdownLabel.uppercased())
                    .font(.harbor(size: 10, weight: .semibold))
                    .foregroundStyle(Theme.accent)
                    .padding(.horizontal, 6)
                    .padding(.vertical, 2)
                    .background(Theme.accent.opacity(0.14), in: Capsule())
                Text(moment.title)
                    .font(.harbor(size: 13, weight: .semibold))
                    .foregroundStyle(Theme.textPrimary)
                    .lineLimit(1)
                Spacer()
                Button(action: onDismiss) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .semibold))
                        .foregroundStyle(Theme.textMuted)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Dismiss meeting prep")
            }

            if !moment.prepBullets.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(moment.prepBullets, id: \.self) { bullet in
                        Text("\u{2022} \(bullet)")
                            .font(.harbor(size: 12))
                            .foregroundStyle(Theme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }

            HStack(spacing: 8) {
                Button(action: onStartMeet) {
                    HStack(spacing: 5) {
                        Image(systemName: "waveform")
                            .font(.system(size: 11, weight: .medium))
                        Text("Start local Meet notes")
                            .font(.harbor(size: 12, weight: .medium))
                    }
                    .foregroundStyle(Theme.textPrimary)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Color.white.opacity(0.12), in: Capsule())
                }
                .buttonStyle(.plain)
                Spacer()
            }
        }
        .padding(12)
        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(Color.white.opacity(0.12), lineWidth: 1)
        )
    }
}

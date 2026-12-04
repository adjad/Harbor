import Foundation

/// SLOT for the WhatsApp builder: sends one WhatsApp message the person already
/// approved on a confirmation card (send_chat with app "whatsapp"). The service
/// emits a `send_whatsapp` event with `action_id`, `to` and `text` and waits for
/// `POST /assistant/action_result` with that action_id, exactly as for
/// OutboundSender.sendMessage. `ok` must be true only when the message really went
/// out; anything else is reported as not sent, with a plain reason.
///
/// Until the builder fills it in, every send is refused: nothing leaves the Mac.
enum WhatsAppSender {
    static let notAvailable = "WhatsApp sending isn't available in this build yet."

    static func send(actionId: String, to: String, text: String) {
        guard !actionId.isEmpty else { return }
        post(actionId: actionId, ok: false, error: notAvailable)
    }

    /// The same delivery as OutboundSender's: checked and retried, keyed by action_id.
    private static func post(actionId: String, ok: Bool, error: String) {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/action_result"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: [
            "action_id": actionId, "ok": ok, "error": error, "status": "not_attempted", "dispatch_started": false,
        ] as [String: Any])
        req.timeoutInterval = 10
        Task.detached(priority: .userInitiated) {
            _ = await ResultPost.deliver {
                let (_, response) = try await URLSession.shared.data(for: req)
                return (response as? HTTPURLResponse)?.statusCode ?? 0
            }
        }
    }
}

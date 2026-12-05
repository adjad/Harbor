import AppKit
import SwiftUI

/// The Copy control under a finished Ask answer, in the notch and the chat
/// window. The rule for when it shows, and what it copies, is pure so
/// scripts/test_answer_copy_contract.sh can check it without the app.
enum AnswerCopy {
    /// How long the control says "Copied" before it goes back to Copy.
    static let confirmationSeconds: Double = 1.5

    /// The text a Copy tap puts on the pasteboard, or nil when the answer gets no
    /// Copy control: still streaming, an error line, a reply that is waiting on
    /// an approval or a draft card, or nothing but whitespace. Like Ideate's
    /// Copy, it is the answer's own text (Markdown source), trimmed at the ends.
    static func text(_ answer: String, finished: Bool, isError: Bool, awaitsDecision: Bool = false) -> String? {
        guard finished, !isError, !awaitsDecision else { return nil }
        let trimmed = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    static func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }
}

/// A small, quiet Copy icon. After a tap it reads "Copied" with a checkmark for
/// `AnswerCopy.confirmationSeconds`, then returns. Font and color come from the
/// row it sits in.
struct AnswerCopyButton: View {
    let text: String
    @State private var copiedAt: Date?

    var body: some View {
        Button {
            AnswerCopy.copy(text)
            let now = Date()
            copiedAt = now
            Task { @MainActor in
                try? await Task.sleep(nanoseconds: UInt64(AnswerCopy.confirmationSeconds * 1_000_000_000))
                if copiedAt == now { copiedAt = nil }
            }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: copiedAt == nil ? "doc.on.doc" : "checkmark")
                if copiedAt != nil { Text("Copied") }
            }
            // A 24 pt tall hit area, like the links beside it.
            .padding(.vertical, 6).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(copiedAt == nil ? "Copy" : "Copied")
        .accessibilityLabel(copiedAt == nil ? "Copy answer" : "Copied")
    }
}

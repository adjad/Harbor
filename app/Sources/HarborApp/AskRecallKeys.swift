import AppKit
import Carbon.HIToolbox
import SwiftUI

/// ↑/↓ for AskRecall in the notch's Ask field. A local key monitor, like the
/// search panel's (AppDelegate.installSearchKeyMonitor): the field's editor
/// would take the arrows as caret moves before a SwiftUI key handler saw them.
/// It acts only on a plain ↑ or ↓, in this panel while it has the keyboard, with
/// the Ask field focused (`enabled`), no input method composing, no command list
/// showing, and the field empty or still holding the question it put there.
/// Everything else (Brief's arrows, other pages, other windows) passes through.
struct AskRecallKeys: NSViewRepresentable {
    let model: OverlayModel
    let enabled: Bool

    func makeNSView(context: Context) -> MonitorView {
        let view = MonitorView()
        view.model = model
        view.enabled = enabled
        return view
    }

    func updateNSView(_ view: MonitorView, context: Context) {
        view.model = model
        view.enabled = enabled
    }

    static func dismantleNSView(_ view: MonitorView, coordinator: ()) {
        view.stop()
    }

    final class MonitorView: NSView {
        weak var model: OverlayModel?
        var enabled = false
        private var monitor: Any?
        private var recall = AskRecall()

        // Never in the way of a click.
        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if window == nil { stop() } else { start() }
        }

        private func start() {
            guard monitor == nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
                // handle returns nil to swallow the arrow; only a gone view passes it on.
                guard let self else { return event }
                return self.handle(event)
            }
        }

        func stop() {
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
            recall.end()
        }

        private func handle(_ event: NSEvent) -> NSEvent? {
            let key: AskRecall.Key
            switch Int(event.keyCode) {
            case kVK_UpArrow: key = .up
            case kVK_DownArrow: key = .down
            default: return event
            }
            guard enabled, let model, let window, event.window === window, window.isKeyWindow,
                  model.tab == .ask,
                  // ⇧/⌥/⌘/⌃ arrows select or jump in the text as usual.
                  event.modifierFlags.intersection([.shift, .option, .command, .control]).isEmpty,
                  let editor = window.firstResponder as? NSTextView,
                  !editor.hasMarkedText(),
                  // The focused editor is the Ask field's, showing what the model holds.
                  editor.string == model.input,
                  model.commandSuggestions.isEmpty
            else { return event }
            let field = model.input
            switch recall.step(key, field: field, history: AskRecall.history(
                userTurns: model.turns.filter { $0.role == "user" }.map(\.text))) {
            case .pass:
                return event
            case .stay:
                return nil
            case .set(let text):
                model.input = text
                return nil
            }
        }
    }
}

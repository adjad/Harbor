import AppKit

/// App control's only mark on screen: a rounded outline around the element
/// Harbor is about to act on, for about 0.6 s, then a short fade (none with
/// Reduce Motion). The window is borderless, transparent, click-through, above
/// normal windows and left out of screen capture.
@MainActor
enum ScreenHighlight {
    private static var window: NSPanel?
    private static var generation = 0
    private static let lineWidth: CGFloat = 3
    private static let margin: CGFloat = 4
    private static let shown: TimeInterval = 0.45
    private static let fade: TimeInterval = 0.15

    /// Outlines `axFrame` (Accessibility coordinates: global, top-left origin).
    static func show(axFrame: CGRect) {
        // AX and AppKit global spaces are both anchored to the primary display
        // (the one at AppKit's origin, which NSScreen.screens lists first).
        guard let primary = NSScreen.screens.first(where: { $0.frame.origin == .zero }) ?? NSScreen.screens.first
        else { return }
        let target = ScreenLogic.appKitRect(fromAX: axFrame, primaryHeight: primary.frame.height)
        let frame = target.insetBy(dx: -(margin + lineWidth), dy: -(margin + lineWidth))
        guard frame.width.isFinite, frame.height.isFinite, frame.width < 20_000, frame.height < 20_000 else { return }

        let panel = window ?? make()
        window = panel
        generation += 1
        let mine = generation
        panel.setFrame(frame, display: false)
        panel.contentView?.needsDisplay = true
        panel.alphaValue = 1
        panel.orderFrontRegardless()

        let reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        Task { @MainActor in
            try? await Task.sleep(nanoseconds: UInt64((reduceMotion ? shown + fade : shown) * 1_000_000_000))
            guard generation == mine, let panel = window else { return }
            if reduceMotion {
                panel.orderOut(nil)
                return
            }
            NSAnimationContext.runAnimationGroup({ context in
                context.duration = fade
                panel.animator().alphaValue = 0
            }, completionHandler: {
                Task { @MainActor in
                    if generation == mine { window?.orderOut(nil) }
                }
            })
        }
    }

    static func hide() {
        generation += 1
        window?.orderOut(nil)
    }

    private static func make() -> NSPanel {
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.level = .floating
        panel.sharingType = .none
        panel.isReleasedWhenClosed = false
        panel.hidesOnDeactivate = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .transient, .ignoresCycle]
        panel.contentView = OutlineView(lineWidth: lineWidth)
        return panel
    }

    private final class OutlineView: NSView {
        let lineWidth: CGFloat

        init(lineWidth: CGFloat) {
            self.lineWidth = lineWidth
            super.init(frame: .zero)
        }

        required init?(coder: NSCoder) { return nil }

        override func draw(_ dirtyRect: NSRect) {
            let rect = bounds.insetBy(dx: lineWidth / 2, dy: lineWidth / 2)
            let path = NSBezierPath(roundedRect: rect, xRadius: 6, yRadius: 6)
            path.lineWidth = lineWidth
            NSColor.controlAccentColor.withAlphaComponent(0.9).setStroke()
            path.stroke()
        }
    }
}

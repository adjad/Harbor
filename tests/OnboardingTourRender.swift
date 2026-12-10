import AppKit
import SwiftUI

// Renders setup's tour pictures and the crossfade between them to PNGs, for review
// (never a gate). Invented sample data only; nothing reads this Mac's data.
// Usage: compiled with the app sources (scripts/render_onboarding_tour.sh), then
//   ./render <output folder>
@main
enum OnboardingTourRender {
    @MainActor static func png(_ view: some View, width: CGFloat, to url: URL) {
        let host = NSHostingView(rootView: view.frame(width: width).padding(16).background(Theme.surface)
            .environment(\.colorScheme, .dark))
        let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: width + 32, height: 900),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: .darkAqua)
        window.contentView = host
        window.setContentSize(host.fittingSize)
        window.orderFrontRegardless()
        RunLoop.main.run(until: Date().addingTimeInterval(0.3))
        host.layoutSubtreeIfNeeded()
        guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { return }
        host.cacheDisplay(in: host.bounds, to: rep)
        try? rep.representation(using: .png, properties: [:])?.write(to: url)
        window.close()
        print("wrote \(url.lastPathComponent) \(Int(host.bounds.width))x\(Int(host.bounds.height))")
    }

    static func main() {
        let out = URL(fileURLWithPath: CommandLine.arguments.dropFirst().first ?? ".")
        try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        _ = NSApplication.shared
        NSApp.setActivationPolicy(.accessory)
        MainActor.assumeIsolated {
            png(OnboardingBriefMock(), width: 560, to: out.appendingPathComponent("mock-1-brief.png"))
            png(OnboardingDayMock(), width: 560, to: out.appendingPathComponent("mock-2-day.png"))
            png(OnboardingAskMock(), width: 560, to: out.appendingPathComponent("mock-3-ask.png"))
            for page in OnboardingTour.pages.indices {
                png(OnboardingTourView(page: page), width: 584, to: out.appendingPathComponent("tour-page-\(page + 1).png"))
            }
            // The crossfade Brief → Day, as the tour draws it: both pictures in one frame,
            // opacities eased over OnboardingTour.fade.
            for (i, t) in [0.0, 0.25, 0.5, 0.75, 1.0].enumerated() {
                let eased = t < 0.5 ? 2 * t * t : 1 - pow(-2 * t + 2, 2) / 2
                // As the tour draws it: one frame size, Brief fully drawn underneath, Day over it.
                let frame = EqualHeightStack {
                    OnboardingBriefMock()
                    OnboardingDayMock().opacity(eased)
                }
                png(frame, width: 560, to: out.appendingPathComponent("fade-\(i + 1)-t\(Int(t * 100)).png"))
            }
        }
    }
}

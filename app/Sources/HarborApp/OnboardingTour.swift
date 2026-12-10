import SwiftUI

// A short look at Brief, Day and Ask while the model downloads (How to use).
// Sample cards only, each marked "Example": nothing here reads the person's
// data, asks the service or the model, or can be clicked into doing anything.

enum OnboardingTour {
    struct Page: Equatable {
        let tab: String
        let line: String
    }

    /// One page per notch tab, in the notch's order of a morning.
    static let pages: [Page] = [
        Page(tab: "Brief", line: "Each morning Harbor gathers what needs you, and gets a reply ready for you to check."),
        Page(tab: "Day", line: "Your meetings and to-dos in time order, so you can see the shape of your day."),
        Page(tab: "Ask", line: "Ask in your own words. Harbor looks through your mail, calendar and notes to answer."),
    ]

    /// Where Next and Back lead, staying on the pages. Pure.
    static func step(_ page: Int, by delta: Int) -> Int {
        min(max(page + delta, 0), pages.count - 1)
    }

    /// "2 of 3", for the dots' accessibility value. Pure.
    static func position(_ page: Int) -> String { "\(page + 1) of \(pages.count)" }

    /// The pictures' motion (0.2.2, the owner: "looks a bit weird"). Each picture holds
    /// `hold` seconds, then crossfades to the next over `fade`, in one fixed frame as tall
    /// as the tallest picture, so nothing below moves. Hovering pauses it; Reduce Motion
    /// stops it (Back and Next still turn, with a plain fade).
    static let hold: Double = 3.0
    static let fade: Double = 0.4

    /// The page after `page`, back to the first after the last. Pure.
    static func next(_ page: Int) -> Int { (page + 1) % pages.count }

    /// A page's opacity: the shown one 1, the one fading out 1 underneath it until the fade
    /// ends, the rest 0. Pure.
    static func opacity(_ index: Int, page: Int, leaving: Int?) -> Double {
        index == page || index == leaving ? 1 : 0
    }

    /// Whether the pictures turn by themselves right now. Pure.
    static func advances(hovering: Bool, reduceMotion: Bool) -> Bool { !hovering && !reduceMotion }

    /// On every sample card, not only the header.
    static let cardMark = "EXAMPLE"

    // The examples, kept here so the copy can be checked. Invented names and times.
    static let briefHeroTitle = "Study for STAT 101 midterm"
    static let briefHeroBody = "You're free 2\u{2013}3 PM after Lab. I can hold that hour."
    static let briefHeroButton = "Block 2\u{2013}3 PM?"
    static let briefTitle = "Reply to Sam about Friday's dinner"
    static let briefBody = "Sam asked if 7 still works. I wrote a short yes for you to read first."
    static let briefButton = "Review reply"
    static let dayRows: [(time: String, title: String)] = [
        ("9:30", "Team stand-up"),
        ("12:00", "Lunch with Priya"),
        ("Due 5 PM", "Send the budget draft"),
        ("Anytime", "Call the dentist"),
    ]
    static let askQuestion = "What's due this week?"
    static let askAnswer = "Your budget draft is due Thursday at 5 PM, and the STAT 101 problem set is due Friday morning."
}

struct OnboardingTourView: View {
    @State private var page: Int
    @State private var hovering = false
    /// The page fading out: it stays fully drawn under the incoming one until the fade
    /// ends, so the frame never dims halfway (two half-clear black frames did).
    @State private var leaving: Int?
    /// Bumped by every turn, so a click restarts the hold instead of cutting it short.
    @State private var turns = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// `page`: where it starts (0 in setup; the checks and renders start on each).
    init(page: Int = 0) { _page = State(initialValue: page) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Text("A quick look").font(.system(size: 13, weight: .medium))
                OnboardingPill(text: "Example")
                Spacer()
                dots
            }
            // Every page's words and picture are laid out at once, one over another, each
            // as tall as the tallest (so their frames line up exactly), and only the shown
            // one is opaque: the frame never changes size.
            EqualHeightStack {
                ForEach(OnboardingTour.pages.indices, id: \.self) { index in
                    pageView(index)
                        .opacity(OnboardingTour.opacity(index, page: page, leaving: leaving))
                        .zIndex(index == page ? 2 : index == leaving ? 1 : 0)
                        .accessibilityHidden(index != page)
                }
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
            HStack {
                Button("Back") { turn(to: OnboardingTour.step(page, by: -1)) }
                    .buttonStyle(FirstRunButtonStyle())
                    .disabled(page == 0)
                    .accessibilityHint("Example pages only; nothing is changed")
                Spacer()
                // On the last page it goes back to the first: said plainly.
                Button(page == OnboardingTour.pages.count - 1 ? "Start over" : "Next") { turn(to: OnboardingTour.next(page)) }
                    .buttonStyle(FirstRunButtonStyle())
                    .accessibilityHint("Example pages only; nothing is changed")
            }
        }
        .padding(14)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.white.opacity(0.03)))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.hairline))
        .padding(.bottom, 14)
        .onHover { hovering = $0 }
        .task(id: TurnClock(turns: turns, runs: OnboardingTour.advances(hovering: hovering, reduceMotion: reduceMotion))) {
            guard OnboardingTour.advances(hovering: hovering, reduceMotion: reduceMotion) else { return }
            try? await Task.sleep(nanoseconds: UInt64(OnboardingTour.hold * 1_000_000_000))
            guard !Task.isCancelled else { return }
            turn(to: OnboardingTour.next(page))
        }
    }

    private struct TurnClock: Equatable { let turns: Int; let runs: Bool }

    private func pageView(_ index: Int) -> some View {
        let current = OnboardingTour.pages[index]
        return VStack(alignment: .leading, spacing: 8) {
            Text(current.tab).font(.system(size: 12, weight: .semibold)).foregroundStyle(OnboardingPalette.lilac)
                .accessibilityAddTraits(.isHeader)
            Text(current.line).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            Group {
                switch index {
                case 0: OnboardingBriefMock()
                case 1: OnboardingDayMock()
                default: OnboardingAskMock()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Example \(current.tab)")
        }
    }

    private func turn(to target: Int) {
        guard target != page else { return }
        leaving = page
        withAnimation(.easeInOut(duration: OnboardingTour.fade)) { page = target } completion: {
            if leaving != nil, page == target { leaving = nil }
        }
        turns += 1
    }

    private var dots: some View {
        HStack(spacing: 5) {
            ForEach(OnboardingTour.pages.indices, id: \.self) { i in
                Capsule().fill(i == page ? Theme.textPrimary : Theme.textMuted.opacity(0.5))
                    .frame(width: i == page ? 14 : 6, height: 6)
                    .contentShape(Rectangle())
                    .onTapGesture { turn(to: i) }
            }
        }
        .animation(.easeInOut(duration: OnboardingTour.fade), value: page)
        .accessibilityElement()
        .accessibilityLabel("Page")
        .accessibilityValue(OnboardingTour.position(page))
    }
}

/// Lays its children over one another, each given the tallest child's height at the
/// width offered: the tour's pages share one frame whose size never changes.
struct EqualHeightStack: Layout {
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width
        let sizes = subviews.map { $0.sizeThatFits(ProposedViewSize(width: width, height: nil)) }
        return CGSize(width: width ?? sizes.map(\.width).max() ?? 0, height: sizes.map(\.height).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for subview in subviews {
            subview.place(at: bounds.origin, anchor: .topLeading,
                          proposal: ProposedViewSize(width: bounds.width, height: bounds.height))
        }
    }
}

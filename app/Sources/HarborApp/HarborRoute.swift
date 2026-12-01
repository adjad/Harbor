import Foundation

/// A part of Harbor someone asked to see. Every control that opens a part of the
/// app names one of these and hands it to `HarborRouter`, so moving a feature
/// (into the notch, or into the Harbor window) changes one handler in
/// AppDelegate rather than every button that leads to it.
enum HarborRoute: Equatable {
    /// A chat in the Harbor window, by service session id. Nil opens the window's
    /// current chat (a new one when none is selected); an empty id opens a new chat.
    case chat(sessionId: String?)
    /// The Harbor window's Chats section even when the window is open on another
    /// section: the notch's "All chats in the Harbor window".
    case chatList
    case today(focus: TodayFocus)
    case research
    case memory(MemoryFocus)
    /// Settings, in the notch, on the section last left.
    case settings
    /// Setup forward: the first-run window, the setup guide standing in for it, or
    /// the notch's setup card.
    case setup
    /// Getting to know you, in the notch (KnowYouView.swift).
    case knowYou

    enum TodayFocus: Equatable {
        case attention, plan

        /// TodayView's tab index: 0 is "Needs my attention", 1 is "Day plan".
        var tab: Int { self == .attention ? 0 : 1 }
    }

    /// The Harbor window's Memory tabs: saved facts and corrections, the routines
    /// Harbor has learned, what the user told Harbor about themselves, and memories
    /// waiting for review.
    enum MemoryFocus: Equatable, CaseIterable {
        case facts, routines, about, review

        var title: String {
            switch self {
            case .facts: return "Facts"
            case .routines: return "Routines"
            case .about: return "About you"
            case .review: return "Review"
            }
        }
    }
}

/// The one place routes are opened. AppDelegate installs the handler at launch;
/// without one (the QA harnesses, which install no AppDelegate) opening a route
/// does nothing.
@MainActor
final class HarborRouter {
    static let shared = HarborRouter()
    var handler: ((HarborRoute) -> Void)?

    func open(_ route: HarborRoute) { handler?(route) }
}

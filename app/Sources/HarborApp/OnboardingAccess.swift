import Foundation

// The last onboarding page, "Almost done": what it offers and in what order.
// Setup itself asks only for Calendar, Reminders and Contacts
// (FirstRunPermissions.Item.setup); this page adds the access that needs System
// Settings. Everything on it is optional, and finishing it with nothing granted
// finishes setup exactly as before. Screen Recording and the microphone are not
// asked here: they are asked when first used. Foundation only, so a check can
// compile it alone.
//
// 2026-12-17, the owner: plain words for someone who isn't confident with a Mac.
// Each row says what it lets Harbor do, in everyday terms; the names macOS uses
// ("Full Disk Access") stay, so the person can find them in System Settings.

enum OnboardingAccessPage {
    static let title = "Almost done"
    static let subtitle = "A few extras, all optional. Harbor works without them, and you can turn any of them on later in Settings."

    /// A row on the page. Full Disk Access is the main one; the others sit below it.
    enum Row: String, CaseIterable, Equatable {
        case fullDiskAccess, messagesAutomation, mailNotesAutomation

        var title: String {
            switch self {
            case .fullDiskAccess: return "Full Disk Access"
            case .messagesAutomation: return "Send texts for you"
            case .mailNotesAutomation: return "Read Mail and Notes while they're open"
            }
        }

        var detail: String {
            switch self {
            case .fullDiskAccess:
                return "Lets Harbor read Mail, Messages and Notes even when those apps are closed, "
                    + "so it can spot deadlines and replies you owe."
            case .messagesAutomation:
                return "Lets Harbor send a text through the Messages app, only after you've said yes in Ask."
            case .mailNotesAutomation:
                return "Another way for Harbor to read Mail and Notes, if you'd rather not turn on Full Disk Access."
            }
        }
    }

    /// Top to bottom.
    static let order: [Row] = [.fullDiskAccess, .messagesAutomation, .mailNotesAutomation]

    /// Only Full Disk Access is drawn large; the rest are the quiet optional list.
    static func isProminent(_ row: Row) -> Bool { row == .fullDiskAccess }

    /// The button on Full Disk Access: it opens System Settings, since macOS can't ask.
    static let openSettingsTitle = "Open System Settings"
    static let doneTitle = "Done \u{2014} open Harbor"
    static let grantedLabel = "Allowed"
    static let notGrantedLabel = "Not allowed yet"
    static let optionalHeading = "Also optional"
    /// Said under the optional rows: nothing here is needed to finish.
    static let footnote = "Screen Recording and the microphone are asked for the first time you use them."

    /// What the page's footer shows: the page can always be finished.
    static let canFinishWithNothingGranted = true

    /// The Brief's "deadlines in your mail" check (service/mail_memory) reads only the
    /// Apple Mail app's store on this Mac; a Google sign-in is used there only to sort
    /// Gmail's tabs. Mail read in a web browser never reaches it, so someone who never
    /// opens the Mail app is told plainly, instead of finding no deadlines and
    /// wondering why (2026-12-17, the owner's ask).
    /// Connecting Google still lets the Brief and Ask read Gmail itself.
    static let appleMailOnly = "Harbor finds deadlines in the Apple Mail app only. "
        + "Read Gmail in a web browser? Connect Google on the Google step so the Brief and Ask can read it."
    /// The same, in one line, under Full Disk Access on Your apps, where Google is the next step.
    static let appleMailOnlyShort = "Mail means the Apple Mail app. Read Gmail in a web browser? "
        + "Harbor can't see that here, so connect Google on the next step."

    /// After Full Disk Access is switched on, macOS sometimes needs Harbor to quit and
    /// reopen before it applies. Said before the trip, so it isn't a surprise.
    static let reopenHeadsUp = "After you switch it on, Harbor may need to quit and reopen. "
        + "If it does, it offers a Reopen Harbor button here, and setup picks up where you left off."

    /// The first answer loads the model into memory, which on some Macs takes about
    /// 20 seconds (the 2026-12 tester: 15 to 21 s to the first word). Said gently,
    /// before the first question, so a wait isn't read as "Ask doesn't work".
    static let firstAnswerLine = "Your first question can take about 20 seconds on some Macs while Harbor warms up. "
        + "After that, answers come much quicker."
}

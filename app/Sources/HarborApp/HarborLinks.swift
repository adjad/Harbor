import Foundation

/// The public pages Harbor links to from Settings, first-run setup and
/// report cards. Every link opens in the browser; nothing is sent from
/// the app when one is opened.
enum HarborLinks {
    static let privacyPolicy = URL(string: "https://github.com/adjad/Harbor/blob/main/PRIVACY.md")!
    static let terms = URL(string: "https://github.com/adjad/Harbor/blob/main/TERMS.md")!
    static let support = URL(string: "https://github.com/adjad/Harbor/blob/main/SUPPORT.md")!
    static let reportIssue = URL(string: "https://github.com/adjad/Harbor/issues/new/choose")!
    static let acknowledgements = URL(string: "https://github.com/adjad/Harbor/blob/main/THIRD_PARTY_NOTICES.md")!
    static let source = URL(string: "https://github.com/adjad/Harbor")!
}

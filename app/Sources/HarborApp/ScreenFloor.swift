import Foundation

/// App control's never list: the apps and windows Harbor refuses to read or act
/// in, whatever the backend asks. Data only; the matching rules are pure
/// functions in ScreenLogic (`floorReason`, `settingsReason`) so they can be
/// checked without Accessibility.
///
/// service/screen/risk.py has the matching list on the backend side. Change both
/// together: the backend refuses first, and this list is the floor that holds
/// even when the backend is wrong.
///
/// Bundle ids are compared lower-cased. Names are compared lower-cased against
/// the app's localized name.
enum ScreenFloor {
    // MARK: Password managers

    static let passwordBundleIDs: Set<String> = [
        "com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
        "com.agilebits.onepassword4", "com.bitwarden.desktop", "com.apple.keychainaccess",
        "com.apple.passwords", "com.dashlane.dashlanephonefinal", "com.dashlane.dashlane",
        "com.lastpass.lastpass", "com.lastpass.lastpassmacdesktop", "org.keepassxc.keepassxc",
        "com.hicknhacksoftware.macpass", "in.sinew.enpass-desktop", "in.sinew.enpass",
        "me.proton.pass.electron", "me.proton.pass", "com.nordsec.nordpass",
        "com.markmcguill.strongbox.mac", "com.keepersecurity.passwordmanager",
    ]
    /// Vendors that make only password products: any of their bundles counts.
    static let passwordBundlePrefixes: [String] = [
        "com.1password.", "com.agilebits.", "com.bitwarden.", "com.lastpass.", "com.dashlane.",
        "org.keepassxc.", "in.sinew.enpass", "me.proton.pass", "com.nordsec.nordpass",
        "com.keepersecurity.",
    ]
    /// Name prefixes, for a build or helper whose bundle id isn't known.
    static let passwordNamePrefixes: [String] = [
        "1password", "bitwarden", "dashlane", "lastpass", "keepassxc", "enpass", "nordpass",
        "proton pass", "keychain access", "macpass", "strongbox", "keeper password",
    ]
    /// Whole names only: these words are too common to match as prefixes.
    static let passwordNames: Set<String> = ["passwords"]

    // MARK: macOS sign-in, permission and authentication agents

    static let systemAgentBundleIDs: Set<String> = [
        "com.apple.securityagent", "com.apple.coreservices.uiagent", "com.apple.usernotificationcenter",
        "com.apple.coreautha", "com.apple.coreauthd", "com.apple.localauthentication.uiagent",
        "com.apple.accessibility.universalaccessauthwarn", "com.apple.loginwindow",
        "com.apple.tccd", "com.apple.tcc", "com.apple.authorizationhost",
    ]
    static let systemAgentBundlePrefixes: [String] = [
        "com.apple.localauthentication", "com.apple.tcc.", "com.apple.securityagent",
    ]
    static let systemAgentNames: Set<String> = [
        "securityagent", "coreautha", "coreauthd", "coreservicesuiagent", "usernotificationcenter",
        "universalaccessauthwarn", "loginwindow", "tccd", "authorizationhost",
        "localauthenticationuiagent",
    ]

    // MARK: Terminals

    static let terminalBundleIDs: Set<String> = [
        "com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp-stable", "dev.warp.warp",
        "net.kovidgoyal.kitty", "com.github.wez.wezterm", "org.alacritty", "io.alacritty",
        "com.mitchellh.ghostty", "co.zeit.hyper",
    ]
    static let terminalBundlePrefixes: [String] = [
        "dev.warp.", "com.googlecode.iterm2", "com.mitchellh.ghostty", "com.github.wez.wezterm",
    ]
    static let terminalNames: Set<String> = [
        "terminal", "iterm", "iterm2", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper",
    ]

    // MARK: Harbor itself

    /// Harbor's own bundle id is added at run time (Bundle.main); these cover
    /// its helpers and other builds.
    static let harborBundlePrefixes: [String] = ["com.harbor."]

    // MARK: System Settings

    static let settingsBundleIDs: Set<String> = ["com.apple.systempreferences", "com.apple.settings"]
    static let settingsNames: Set<String> = ["system settings", "system preferences"]

    /// Words that, in any window or sheet title or the selected sidebar row of
    /// System Settings, put the whole window off limits. Compared case- and
    /// diacritic-insensitively as substrings.
    static let settingsSensitiveWords: [String] = [
        "privacy", "security", "password", "users & groups", "users and groups", "login items",
        "touch id", "lock screen", "accessibility", "screen recording", "full disk access",
        "input monitoring", "automation", "developer tools", "profiles", "network extensions",
        "login password", "passkeys", "filevault",
    ]
}

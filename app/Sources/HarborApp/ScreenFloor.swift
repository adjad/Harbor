import Foundation

/// App control's never list: the apps Harbor refuses to read or act in,
/// whatever the backend asks. Data only; the matching rule is the pure
/// function `ScreenLogic.floorReason`, so it can be checked without
/// Accessibility.
///
/// service/screen/risk.py has the matching list on the backend side. Change both
/// together: the backend refuses first, and this list is the floor that holds
/// even when the backend is wrong.
///
/// Bundle ids are compared lower-cased, exactly or by prefix. Names are
/// compared lower-cased against the app's localized name (and, for `open`, the
/// bundle's name and file name): whole names exactly, name prefixes by prefix.
enum ScreenFloor {
    struct Listing {
        /// The refusal's detail, one plain sentence.
        let reason: String
        let bundleIDs: Set<String>
        let bundlePrefixes: [String]
        let names: Set<String>
        let namePrefixes: [String]
    }

    /// Checked in this order; the first match gives the reason.
    static let groups: [Listing] = [passwords, systemAgents, systemSettings, terminals, scripting, codeEditors, remoteControl]

    // MARK: Password managers

    static let passwords = Listing(
        reason: "Harbor never uses password managers.",
        bundleIDs: [
            "com.1password.1password", "com.agilebits.onepassword7", "com.agilebits.onepassword-osx",
            "com.agilebits.onepassword4", "com.bitwarden.desktop", "com.apple.keychainaccess",
            "com.apple.passwords", "com.dashlane.dashlanephonefinal", "com.dashlane.dashlane",
            "com.lastpass.lastpass", "com.lastpass.lastpassmacdesktop", "org.keepassxc.keepassxc",
            "com.hicknhacksoftware.macpass", "in.sinew.enpass-desktop", "in.sinew.enpass",
            "me.proton.pass.electron", "me.proton.pass", "com.nordsec.nordpass",
            "com.markmcguill.strongbox.mac", "com.keepersecurity.passwordmanager",
        ],
        // Vendors that make only password products: any of their bundles counts.
        bundlePrefixes: [
            "com.1password.", "com.agilebits.", "com.bitwarden.", "com.lastpass.", "com.dashlane.",
            "org.keepassxc.", "in.sinew.enpass", "me.proton.pass", "com.nordsec.nordpass",
            "com.keepersecurity.", "com.apple.passwords", "com.apple.keychainaccess",
        ],
        // "passwords" only whole: the word is too common to match as a prefix.
        names: ["passwords"],
        namePrefixes: [
            "1password", "bitwarden", "dashlane", "lastpass", "keepassxc", "enpass", "nordpass",
            "proton pass", "keychain access", "macpass", "strongbox", "keeper password",
        ])

    // MARK: macOS sign-in, permission and authentication agents

    static let systemAgents = Listing(
        reason: "Harbor never uses macOS sign-in or permission dialogs.",
        bundleIDs: [
            "com.apple.securityagent", "com.apple.coreservices.uiagent", "com.apple.usernotificationcenter",
            "com.apple.coreautha", "com.apple.coreauthd", "com.apple.localauthentication.uiagent",
            "com.apple.accessibility.universalaccessauthwarn", "com.apple.loginwindow",
            "com.apple.tccd", "com.apple.tcc", "com.apple.authorizationhost",
        ],
        bundlePrefixes: ["com.apple.localauthentication", "com.apple.tcc.", "com.apple.securityagent"],
        names: [
            "securityagent", "coreautha", "coreauthd", "coreservicesuiagent", "coreservices ui agent",
            "usernotificationcenter", "universalaccessauthwarn", "loginwindow", "tccd", "authorizationhost",
            "localauthenticationuiagent",
        ],
        namePrefixes: [])

    // MARK: System Settings, as a whole

    static let systemSettings = Listing(
        reason: "Harbor never changes System Settings.",
        bundleIDs: ["com.apple.systempreferences", "com.apple.settings"],
        // Pane extensions and helpers of either.
        bundlePrefixes: ["com.apple.systempreferences.", "com.apple.settings.", "com.apple.systemsettings"],
        names: ["system settings", "system preferences"],
        namePrefixes: [])

    // MARK: Terminals

    static let terminals = Listing(
        reason: "Harbor never uses terminal apps.",
        bundleIDs: [
            "com.apple.terminal", "com.googlecode.iterm2", "dev.warp.warp-stable", "dev.warp.warp",
            "net.kovidgoyal.kitty", "com.github.wez.wezterm", "org.alacritty", "io.alacritty",
            "com.mitchellh.ghostty", "co.zeit.hyper", "org.tabby", "com.raphaelamorim.rio",
            "com.github.swordfish90.cool-retro-term",
        ],
        bundlePrefixes: [
            "dev.warp.", "com.googlecode.iterm2", "com.mitchellh.ghostty", "com.github.wez.wezterm",
            "org.tabby", "com.raphaelamorim.rio", "net.kovidgoyal.kitty",
        ],
        names: [
            "terminal", "iterm", "iterm2", "warp", "kitty", "wezterm", "alacritty", "ghostty", "hyper",
            "tabby", "rio", "cool-retro-term",
        ],
        namePrefixes: [])

    // MARK: Script and automation editors

    static let scripting = Listing(
        reason: "Harbor never uses apps that run scripts.",
        bundleIDs: ["com.apple.scripteditor2", "com.apple.automator", "com.apple.shortcuts"],
        bundlePrefixes: ["com.apple.scripteditor", "com.apple.automator", "com.apple.shortcuts"],
        names: ["script editor", "automator", "shortcuts"],
        namePrefixes: [])

    // MARK: Code editors and IDEs (they run code and hold terminals)

    static let codeEditors = Listing(
        reason: "Harbor never uses code editors, which can run code.",
        bundleIDs: [
            "com.microsoft.vscode", "com.microsoft.vscodeinsiders", "com.vscodium", "com.vscodium.codium",
            "com.todesktop.230313mzl4w4u92", "com.exafunction.windsurf", "dev.zed.zed", "dev.zed.zed-preview",
            "com.apple.dt.xcode", "com.sublimetext.4", "com.sublimetext.3", "com.panic.nova",
            "com.google.android.studio",
        ],
        // JetBrains (IntelliJ, PyCharm, Fleet, Toolbox and the rest).
        bundlePrefixes: [
            "com.jetbrains.", "com.microsoft.vscode", "com.vscodium", "dev.zed.zed", "com.sublimetext.",
            "com.apple.dt.xcode", "com.google.android.studio", "com.exafunction.windsurf",
        ],
        names: [
            "visual studio code", "code", "code - insiders", "visual studio code - insiders", "vscodium",
            "cursor", "windsurf", "zed", "zed preview", "xcode", "sublime text", "nova", "android studio",
            "fleet", "aqua",
        ],
        namePrefixes: [
            "intellij idea", "pycharm", "webstorm", "phpstorm", "goland", "clion", "rider", "rubymine",
            "datagrip", "dataspell", "rustrover", "appcode", "jetbrains", "android studio",
            "xcode", "sublime text", "visual studio code",
        ])

    // MARK: Remote control

    static let remoteControl = Listing(
        reason: "Harbor never uses remote-control apps.",
        bundleIDs: [
            "com.apple.screensharing", "com.apple.remotedesktop", "com.apple.remotedesktopagent",
            "com.teamviewer.teamviewer", "com.philandro.anydesk",
        ],
        bundlePrefixes: ["com.apple.screensharing", "com.apple.remotedesktop", "com.teamviewer.", "com.philandro.anydesk"],
        names: ["screen sharing", "remote desktop", "apple remote desktop", "teamviewer", "anydesk"],
        namePrefixes: ["teamviewer", "anydesk"])

    // MARK: Harbor itself

    /// Harbor's own bundle id is added at run time (Bundle.main); these cover
    /// its helpers and other builds.
    static let harborBundlePrefixes: [String] = ["com.harbor."]
}

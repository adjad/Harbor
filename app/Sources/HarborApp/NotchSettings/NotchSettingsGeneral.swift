import ServiceManagement
import SwiftUI

/// General settings, the ones most people change: opening at login, Text size,
/// the skin and its decal (Look), reading answers aloud (Voice), and the extra
/// tabs and Ideate's kind. Setup again and the way to Memory and Research are under Advanced
/// (NotchSettingsSetupLinks).
struct NotchSettingsGeneral: View {
    @ObservedObject var model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    /// The login item, read from macOS as the section appears.
    @StateObject private var launchAtLogin = LaunchAtLogin()
    /// The panel's Text size scale (Theme.textScale reads the same key).
    @AppStorage(Theme.textSizeKey) private var textSize: Double = 1.0
    /// The skin and its decal (HarborSkin reads the same keys).
    @AppStorage(HarborSkin.key) private var skin: String = HarborSkin.classic.rawValue
    @AppStorage(HarborSkin.decalKey) private var showsDecal = false
    /// The wildcard tabs and the Ideate variant, as saved (WildcardTabs).
    @State private var wildcards = WildcardTabs.chosen()
    /// Set when a third tab is pressed at the cap; cleared by the next change.
    @State private var tabsBlockedNote: String?
    @State private var ideateKind = QuaysidePersonaStore.ideateKind()

    /// Passed on to the Voice card.
    private let preset: NotchSettingsPreset

    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        _model = ObservedObject(wrappedValue: model)
        _settings = ObservedObject(wrappedValue: settings)
        self.refreshes = refreshes
        self.preset = preset
        _tabsBlockedNote = State(initialValue: preset.tabsBlockedNote)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.card {
                launchAtLoginRow
                NotchSettingsChrome.hairline
                textSizeRow
            }
            NotchSettingsChrome.groupTitle("Look")
            NotchSettingsChrome.card {
                skinRow
                NotchSettingsChrome.hairline
                decalRow
            }
            NotchSettingsChrome.groupTitle("Voice")
            NotchSettingsVoice(model: model, settings: settings, refreshes: refreshes, preset: preset)
            NotchSettingsChrome.groupTitle("Tabs")
            NotchSettingsChrome.card {
                tabsRow
                if wildcards.contains(.ideate) {
                    NotchSettingsChrome.hairline
                    ideateKindRow
                }
            }
            NotchSettingsChrome.groupTitle("About Harbor")
            NotchSettingsAbout()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .onReceive(NotificationCenter.default.publisher(for: .harborWildcardTabsChanged)) { _ in
            wildcards = WildcardTabs.chosen()
            tabsBlockedNote = nil
            ideateKind = QuaysidePersonaStore.ideateKind()
        }
    }

    // MARK: Rows

    /// Opt-in: off until the person switches it on. Only this switch calls set(_:).
    private var launchAtLoginRow: some View {
        let problem = launchAtLogin.problem
        let line = problem ?? LaunchAtLogin.note(launchAtLogin.status)
            ?? "So it's there at the top of your screen whenever you start your Mac."
        return NotchSettingsRow("Open Harbor when you log in",
                                help: "Adds Harbor to your Mac's Login Items. Switch it off to take it back out.",
                                detailLines: nil) {
            Text(line).foregroundStyle(problem == nil ? Theme.textSecondary : Theme.warn)
        } control: {
            Toggle("Open Harbor when you log in",
                   isOn: Binding(get: { LaunchAtLogin.isOn(launchAtLogin.status) },
                                 set: { launchAtLogin.set($0) }))
                .toggleStyle(NotchSwitch())
        }
        .onAppear { launchAtLogin.read() }
    }

    /// Study, Meet and Ideate as chips, two at most. A picked chip is filled with a
    /// checkmark, a free one is an outline with a plus, and at the cap the third is
    /// dimmed (not disabled): pressing it says what to do instead of doing nothing.
    private var tabsRow: some View {
        NotchSettingsRow(WildcardTabs.rowTitle, help: QuickSettingsText.tabsHelp) {
            VStack(alignment: .leading, spacing: 2) {
                Text(WildcardTabs.rowSubtitle)
                Text("\(WildcardTabs.stateLine(wildcards)) \u{00B7} \(WildcardTabs.countText(wildcards))")
                    .foregroundStyle(Theme.textMuted)
            }
        } control: {
            VStack(alignment: .trailing, spacing: 6) {
                HStack(spacing: 6) {
                    ForEach(WildcardTabs.candidates, id: \.self) { tab in
                        tabChip(tab)
                    }
                }
                if let note = tabsBlockedNote {
                    Text(note).font(.harbor(.body)).foregroundStyle(Theme.warn)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel(note)
                }
            }
        }
    }

    private func tabChip(_ tab: NotchTab) -> some View {
        let on = wildcards.contains(tab)
        let blocked = !on && !WildcardTabs.canAdd(tab, to: wildcards)
        let note = WildcardTabs.blockedNote(for: tab)
        return Button {
            let result = WildcardTabs.press(tab, in: wildcards)
            tabsBlockedNote = result.blockedNote
            if result.blockedNote == nil { wildcards = WildcardTabs.set(result.tabs) }
        } label: {
            NotchSettingsChrome.tabChipLabel(tab.title, on: on)
                .opacity(blocked ? 0.4 : 1)
        }
        .buttonStyle(.plain)
        .fixedSize()
        .help(blocked ? note : WildcardTabs.chipHint(tab, in: wildcards))
        .accessibilityLabel(tab.title)
        .accessibilityValue(WildcardTabs.chipValue(tab, in: wildcards))
        .accessibilityHint(WildcardTabs.chipHint(tab, in: wildcards))
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }

    /// The mode Ideate opens in. Four chips do not fit beside the words, so they sit
    /// in one line under them, or two lines of two at the largest text sizes.
    private var ideateKindRow: some View {
        VStack(alignment: .leading, spacing: 0) {
            NotchSettingsRow("Ideate starts in",
                             help: "The mode Ideate opens in. You can switch modes in the tab at any time.") {
                Text(ideateKind.title)
            }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) { ideateKindChips }
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 6, alignment: .leading),
                                    GridItem(.flexible(), spacing: 6, alignment: .leading)],
                          alignment: .leading, spacing: 6) { ideateKindChips }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Ideate starts in")
        }
    }

    private var ideateKindChips: some View {
        ForEach(IdeateKind.allCases, id: \.self) { kind in
            NotchSettingsChrome.choice(kind.title, chosen: ideateKind == kind) {
                ideateKind = kind
                QuaysidePersonaStore.setIdeateKind(kind)
            }
            .accessibilityLabel(kind.title)
        }
    }

    /// Text size for the panel: three chips. Changing it rebuilds the panel
    /// (OverlayView watches the key), and the Harbor window's chats with it.
    private var textSizeRow: some View {
        NotchSettingsRow("Text size",
                         help: "Makes the text in Harbor's panel larger, settings included, and the text of chats in the Harbor window.") {
            Text(Theme.textSizeChoices.first { abs($0.scale - textSize) < 0.01 }?.label ?? "Default")
        } control: {
            HStack(spacing: 6) {
                ForEach(Theme.textSizeChoices, id: \.label) { choice in
                    let chosen = abs(choice.scale - textSize) < 0.01
                    NotchSettingsChrome.choice(choice.label, chosen: chosen) { textSize = choice.scale }
                        .accessibilityLabel(choice.label)
                }
            }
        }
    }

    /// The skin: four chips. Changing it rebuilds the panel once, as Text size does.
    private var skinRow: some View {
        NotchSettingsRow("Skin",
                         help: "Colours what is selected or switched on, the orb and the decal. The panel stays black, and warnings keep their own red and amber.") {
            Text((HarborSkin(rawValue: skin) ?? .classic).title)
        } control: {
            HStack(spacing: 6) {
                ForEach(HarborSkin.allCases, id: \.self) { choice in
                    NotchSettingsChrome.choice(choice.title, chosen: choice.rawValue == skin) { skin = choice.rawValue }
                        .accessibilityLabel(choice.title)
                }
            }
        }
    }

    private var decalRow: some View {
        NotchSettingsRow("Decal",
                         help: "Faint water across the whole panel, in the skin's colours. It moves slowly, and stays still when your Mac reduces motion.",
                         detailLines: nil) {
            Text("Faint, slow water behind everything in the panel.")
        } control: {
            Toggle("Decal", isOn: $showsDecal).toggleStyle(NotchSwitch())
        }
    }
}

/// Setup again and the way to Memory and Research in the Harbor window: once
/// General's "More", now a group under Advanced.
struct NotchSettingsSetupLinks: View {
    var body: some View {
        NotchSettingsChrome.card {
            setupRow
            NotchSettingsChrome.hairline
            memoryRow
        }
    }

    private var setupRow: some View {
        NotchSettingsRow("Setup", help: QuickSettingsText.setupHelp) {
            Text("Permissions, Google, About you and How to use")
        } control: {
            NotchSettingsChrome.pill("Open") {
                NotificationCenter.default.post(name: .harborOpenPermissions, object: nil)
            }
        }
    }

    /// Personal memory and saved research live in the Harbor window; these open it there.
    private var memoryRow: some View {
        NotchSettingsRow("Memory",
                         help: "Opens the Harbor window on Memory or Research.",
                         detailLines: nil) {
            Text("Review facts, evidence, and possible connections. Opens in the Harbor window.")
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.pill("Open Memory") { HarborRouter.shared.open(.memory(.facts)) }
                    .accessibilityHint("Opens Memory in the Harbor window")
                NotchSettingsChrome.pill("Research") { HarborRouter.shared.open(.research) }
                    .accessibilityHint("Opens Research in the Harbor window")
            }
        }
    }
}

import SwiftUI

/// Harbor's settings, all of them, behind the notch's gear: five single-row tabs
/// (`General`, `Schedule`, `Models`, `Accounts`, `Privacy`) plus an instant search
/// bar that jumps straight to any setting, sub-page, or disclosure.
///
/// There is no Settings window. The panel is non-activating, so nothing here opens
/// a sheet, an alert or a popup menu: confirmations are asked inline, choices are
/// chips, and rare knobs sit behind clean sub-pages or disclosures.
struct QuickSettingsView: View {
    /// Held, not observed: only the header follows it (QuickSettingsHeader), so a
    /// streamed token or a sync tick no longer redraws the open section.
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// The app's one setup guide, for Models › Setup guide. Without one (the render
    /// fixtures) the Models section has no such page.
    var setup: SetupGuideModel?
    /// Off only in the render fixtures, which never contact the service.
    var refreshes = true
    /// The page's room under the header (SurfaceLayout.pageContentCap).
    var cap: CGFloat?
    /// The section showing, as last left.
    @State var section = QuickSettingsSection.saved()
    /// Instant search query across every setting, sub-page, and disclosure.
    @State private var searchQuery = ""
    /// Active search route applied directly to the mounted section preset (zero race).
    @State private var activeRoute: QuickSettingsRoute?
    /// Incremented per search jump so SwiftUI remounts the target section cleanly even on the same tab.
    @State private var routeNonce = 0
    /// State a render fixture starts a section in (an open time list, a pressed chip).
    var preset = NotchSettingsPreset()
    /// The title, search bar, and switcher's laid-out height, which grows with Text size.
    @State private var fixedHeight: CGFloat = QuickSettingsView.startingFixedHeight

    private static var lastFixedHeight: CGFloat?

    private static var startingFixedHeight: CGFloat {
        #if HARBOR_NOTCH_QA
        return estimatedFixedHeight
        #else
        return lastFixedHeight ?? estimatedFixedHeight
        #endif
    }

    private static var estimatedFixedHeight: CGFloat {
        3 * (Theme.iconButtonSize + 4) * Theme.textScale + 2 * spacing
    }

    typealias BriefSlot = NotchBriefSlot

    private static let spacing: CGFloat = 10

    var body: some View {
        VStack(alignment: .leading, spacing: Self.spacing) {
            VStack(alignment: .leading, spacing: Self.spacing) {
                QuickSettingsHeader(model: model, hasSearch: !searchQuery.isEmpty) {
                    searchQuery = ""
                }
                searchBar
                sectionSwitcher
            }
            .background(GeometryReader { geo in
                Color.clear.onAppear { measuredFixed(geo.size.height) }
                    .onChange(of: geo.size.height) { measuredFixed(geo.size.height) }
            })
            CappedScroll(cap: cap.map(scrollCap), reveals: true) {
                Group {
                    if !searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                        searchResultsView
                    } else {
                        sectionBody
                    }
                }
                .frame(maxWidth: .infinity, minHeight: cap.map(sectionFloor), alignment: .topLeading)
                .id(searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "\(section.rawValue)-\(routeNonce)" : "search")
            }
        }
        .onChange(of: section) { _, chosen in chosen.save() }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            searchQuery = ""
            activeRoute = nil
            section = QuickSettingsSection.saved()
        }
        .task {
            guard refreshes else { return }
            settings.refresh()
            await settings.refreshQuick()
        }
    }

    // MARK: Search

    private var searchBar: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass")
                .font(.harbor(size: 11, weight: .medium))
                .foregroundStyle(Theme.textMuted)
                .accessibilityHidden(true)
            TextField("Search settings (gpu, vault, slack, voice, reset)…", text: $searchQuery)
                .textFieldStyle(.plain)
                .font(.harbor(.body))
                .foregroundStyle(Theme.textPrimary)
                .accessibilityLabel("Search settings")
            if !searchQuery.isEmpty {
                Button { searchQuery = "" } label: {
                    Text("Clear")
                        .font(.harbor(.footnote, weight: .medium))
                        .foregroundStyle(Theme.textSecondary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Clear search")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 10).fill(Theme.chipFill))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Theme.chipStroke, lineWidth: 1))
    }

    @ViewBuilder private var searchResultsView: some View {
        let matches = QuickSettingsSearchIndex.search(searchQuery)
        VStack(alignment: .leading, spacing: 10) {
            if matches.isEmpty {
                NotchSettingsChrome.card {
                    NotchSettingsRow("No matching settings",
                                     help: "Try searching for a setting name or feature.") {
                        Text("Try gpu, vault, slack, voice, quiet, draft, or reset.")
                    } control: {
                        NotchSettingsChrome.pill("Clear") { searchQuery = "" }
                    }
                }
            } else {
                NotchSettingsChrome.groupTitle("\(matches.count) matching \(matches.count == 1 ? "setting" : "settings")")
                NotchSettingsChrome.card {
                    ForEach(Array(matches.enumerated()), id: \.element.id) { index, entry in
                        if index > 0 { NotchSettingsChrome.hairline }
                        Button { navigate(to: entry.route) } label: {
                            HStack(spacing: 12) {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(entry.title)
                                        .font(.harbor(.reading, weight: .medium))
                                        .foregroundStyle(Theme.textPrimary)
                                    Text(entry.detail)
                                        .font(.harbor(.footnote))
                                        .foregroundStyle(Theme.textSecondary)
                                        .lineLimit(1)
                                }
                                Spacer(minLength: 8)
                                Text(entry.breadcrumb)
                                    .font(.harbor(.caption, weight: .medium))
                                    .foregroundStyle(Theme.textSecondary)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(Capsule().fill(Theme.chipFill))
                                Image(systemName: "chevron.right")
                                    .font(.harbor(size: 10, weight: .semibold))
                                    .foregroundStyle(Theme.textMuted)
                                    .accessibilityHidden(true)
                            }
                            .padding(.horizontal, NotchSettingsChrome.inset)
                            .padding(.vertical, 10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("\(entry.title), in \(entry.breadcrumb)")
                    }
                }
            }
        }
    }

    private func navigate(to route: QuickSettingsRoute) {
        searchQuery = ""
        activeRoute = route
        routeNonce += 1
        route.section.save()
        if route.section == .models {
            route.modelsPage.save()
        }
        section = route.section
    }

    private var effectivePreset: NotchSettingsPreset {
        guard let route = activeRoute, route.section == section else { return preset }
        var copy = preset
        copy.generalPage = route.generalPage
        copy.schedulePage = route.schedulePage
        if route.section == .models { copy.modelsPage = route.modelsPage }
        copy.accountsPage = route.accountsPage
        copy.openGoogleAdvanced = route.openGoogleAdvanced
        copy.privacyPage = route.privacyPage
        copy.troubleshootingOpen = route.openTroubleshooting
        return copy
    }

    // MARK: Layout

    private func measuredFixed(_ height: CGFloat) {
        if fixedHeight != height { fixedHeight = height }
        if refreshes, model.transientNotice == nil { Self.lastFixedHeight = height }
    }

    private func scrollCap(_ cap: CGFloat) -> CGFloat {
        max(cap - fixedHeight - Self.spacing, SurfaceLayout.minTabScroll)
    }

    private func sectionFloor(_ cap: CGFloat) -> CGFloat {
        min(scrollCap(cap), 300 * Theme.textScale)
    }

    /// Five sections on one line where they fit, otherwise two balanced rows (3 + 2).
    private var sectionSwitcher: some View {
        ViewThatFits(in: .horizontal) {
            sectionButtons(QuickSettingsSection.allCases)
            VStack(alignment: .leading, spacing: 4) {
                sectionButtons(QuickSettingsSection.firstRow)
                sectionButtons(QuickSettingsSection.secondRow)
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Settings sections")
    }

    private func sectionButtons(_ sections: [QuickSettingsSection]) -> some View {
        HStack(spacing: 0) {
            ForEach(sections) { option in
                let chosen = option == section && searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                Button {
                    searchQuery = ""
                    activeRoute = nil
                    section = option
                } label: {
                    Text(option.title)
                        .font(.harbor(.body, weight: chosen ? .semibold : .regular))
                        .foregroundStyle(chosen ? Color.black : Theme.textSecondary)
                        .padding(.horizontal, 12).padding(.vertical, 5)
                        .frame(minHeight: Theme.iconButtonSize)
                        .background(Capsule().fill(chosen ? Color.white : Color.clear))
                        .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .fixedSize()
                .help(option.contents)
                .accessibilityHint(option.contents)
                .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
            }
        }
        .padding(1)
        .overlay(Capsule().strokeBorder(Theme.chipStroke, lineWidth: 1))
    }

    @ViewBuilder private var sectionBody: some View {
        let currentPreset = effectivePreset
        switch section {
        case .general:
            NotchSettingsGeneral(model: model, settings: settings, refreshes: refreshes, preset: currentPreset)
        case .schedule:
            NotchSettingsSchedule(model: model, settings: settings, refreshes: refreshes, preset: currentPreset)
        case .models:
            NotchSettingsModels(model: model, settings: settings, setup: setup, refreshes: refreshes, preset: currentPreset)
        case .accounts:
            NotchSettingsAccounts(model: model, settings: settings, refreshes: refreshes, preset: currentPreset)
        case .privacy:
            NotchSettingsPrivacy(model: model, settings: settings, refreshes: refreshes, preset: currentPreset)
        }
    }
}

/// Settings' title, Done and any passing notice: the part of the page that
/// follows the notch model.
private struct QuickSettingsHeader: View {
    @ObservedObject var model: OverlayModel
    let hasSearch: Bool
    let clearSearch: () -> Void

    var body: some View {
        HStack {
            Text("Settings").font(.harbor(.headline, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                .accessibilityAddTraits(.isHeader)
            Spacer()
            NotchSettingsChrome.doneButton {
                if hasSearch { clearSearch() } else { model.showingQuickSettings = false }
            }
            .keyboardShortcut(.cancelAction)
            .help("Close settings and go back to \(model.tab.stripTab.title)")
        }
        if let notice = model.transientNotice {
            Text(notice).font(.harbor(.footnote)).foregroundStyle(Theme.bad)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// The Brief time whose inline hour list is open.
enum NotchBriefSlot { case morning, evening }

/// What a render fixture opens a section showing. The app itself never sets
/// any of it: every field's default is the section's ordinary starting state.
struct NotchSettingsPreset {
    /// Schedule: the daily summary time whose hour list is open.
    var picking: NotchBriefSlot?
    /// Schedule: the working hours and chosen Brief times, in place of the service's.
    var hours: UserHours?
    /// Voice: the voice list is open.
    var choosingVoice = false
    /// General: the note a third tab pressed at the cap shows.
    var tabsBlockedNote: String?
    /// General: initial sub-page.
    var generalPage: NotchGeneralPage = .overview
    /// Schedule: initial sub-page.
    var schedulePage: NotchSchedulePage = .overview
    /// Google: the account state to show, in place of the service's.
    var google: NotchGoogleModel?
    /// Models: the page to open on, in place of the one last left.
    var modelsPage: NotchModelsPage?
    /// Accounts: initial sub-page.
    var accountsPage: NotchAccountsPage = .overview
    /// Accounts › Google: start with the Advanced OAuth & tools card expanded.
    var openGoogleAdvanced = false
    /// Privacy: initial sub-page.
    var privacyPage: NotchPrivacyPage = .overview
    /// Privacy: start with System & troubleshooting expanded.
    var troubleshootingOpen = false
    /// Legacy fixture field (unused on Privacy overview unless expanded).
    var advancedOpen: Set<NotchAdvancedGroup> = []
    /// Apps: the platform state to show, in place of the service's.
    var apps: PlatformsModel?
    /// Apps: the platform whose chat list is open.
    var appsPicking: String?
}

import SwiftUI

/// Harbor's settings, all of them, behind the notch's gear: one section at a time
/// under a switcher that stays put, scrolling past `cap`. There is no Settings
/// window. Models, cloud keys, Google accounts, privacy sources and everything
/// else that used to need the Harbor window is a section here, built from the
/// same rows (NotchSettings/).
///
/// It binds to the app's one SettingsLoader, so "waiting for confirmation" and
/// "not confirmed" survive the notch collapsing and a change in flight is never
/// shown as done. The panel is non-activating, so nothing here opens a sheet, an
/// alert or a popup menu: a question is asked in its row and a choice is chips.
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
    /// State a render fixture starts a section in (an open time list, a pressed chip).
    var preset = NotchSettingsPreset()
    /// The title and switcher's laid-out height, which grows with Text size.
    /// Starts at the height measured the last time settings were open (or an
    /// estimate before the first), not 0: it is learned a pass after the first
    /// layout, and from 0 the scroll's first cap was too tall and a long section
    /// drew the panel taller for one frame, then shrank.
    @State private var fixedHeight: CGFloat = QuickSettingsView.startingFixedHeight

    /// The title and switcher's height as last measured without a notice under
    /// the title, kept for the app's lifetime so the next open starts right.
    private static var lastFixedHeight: CGFloat?

    /// The kept height, or the estimate. The QA build's render fixtures always
    /// start from the estimate, so a fixture never depends on the ones drawn before it.
    private static var startingFixedHeight: CGFloat {
        #if HARBOR_NOTCH_QA
        return estimatedFixedHeight
        #else
        return lastFixedHeight ?? estimatedFixedHeight
        #endif
    }

    /// Before anything was measured: the title row and one row of section
    /// buttons, each about a capsule button tall, and the gap between them.
    private static var estimatedFixedHeight: CGFloat {
        2 * (Theme.iconButtonSize + 4) * Theme.textScale + spacing
    }

    typealias BriefSlot = NotchBriefSlot

    private static let spacing: CGFloat = 12

    var body: some View {
        VStack(alignment: .leading, spacing: Self.spacing) {
            VStack(alignment: .leading, spacing: Self.spacing) {
                QuickSettingsHeader(model: model)
                sectionSwitcher
            }
            .background(GeometryReader { geo in
                Color.clear.onAppear { measuredFixed(geo.size.height) }
                    .onChange(of: geo.size.height) { measuredFixed(geo.size.height) }
            })
            // One section is built at a time: a section owns its own state and its
            // own reads, and the ones not showing cost nothing. The scroll keeps a
            // steady floor so moving between a short section and a long one does not
            // snap the panel shut and open again.
            CappedScroll(cap: cap.map(scrollCap), reveals: true) {
                sectionBody
                    .frame(maxWidth: .infinity, minHeight: cap.map(sectionFloor), alignment: .topLeading)
                    .id(section)
            }
        }
        .onChange(of: section) { _, chosen in chosen.save() }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            section = QuickSettingsSection.saved()
        }
        .task {
            guard refreshes else { return }
            // Everything the sections show, read once as settings open; each
            // section re-reads its own rows as it appears.
            settings.refresh()
            await settings.refreshQuick()
        }
    }

    // MARK: Layout

    /// A notice under the title comes and goes on its own, so the height kept
    /// for the next open is the one without it.
    private func measuredFixed(_ height: CGFloat) {
        if fixedHeight != height { fixedHeight = height }
        // Only a live panel keeps it; the fixtures (refreshes off) never do.
        if refreshes, model.transientNotice == nil { Self.lastFixedHeight = height }
    }

    /// What's left under the title and switcher.
    private func scrollCap(_ cap: CGFloat) -> CGFloat {
        max(cap - fixedHeight - Self.spacing, SurfaceLayout.minTabScroll)
    }

    /// The least the section area takes: enough for the short sections to share
    /// one height, never more than the room there is.
    private func sectionFloor(_ cap: CGFloat) -> CGFloat {
        min(scrollCap(cap), 300 * Theme.textScale)
    }

    /// One row where all six fit, two rows of three where they don't (the
    /// smallest panel, large text).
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
                let chosen = option == section
                Button { section = option } label: {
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
        switch section {
        case .general:
            NotchSettingsGeneral(model: model, settings: settings, refreshes: refreshes, preset: preset)
        case .brief:
            NotchSettingsBrief(model: model, settings: settings, refreshes: refreshes, preset: preset)
        case .models:
            NotchSettingsModels(model: model, settings: settings, setup: setup, refreshes: refreshes, preset: preset)
        case .phone:
            NotchSettingsPhone(model: model, settings: settings, refreshes: refreshes, preset: preset)
        case .apps:
            NotchSettingsApps(model: model, settings: settings, refreshes: refreshes, preset: preset)
        case .privacy:
            NotchSettingsPrivacy(model: model, settings: settings, refreshes: refreshes, preset: preset)
        case .advanced:
            NotchSettingsAdvanced(model: model, settings: settings, refreshes: refreshes, preset: preset)
        }
    }
}

/// Settings' title, Done and any passing notice: the part of the page that
/// follows the notch model.
private struct QuickSettingsHeader: View {
    @ObservedObject var model: OverlayModel

    var body: some View {
        HStack {
            Text("Settings").font(.harbor(.headline, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                .accessibilityAddTraits(.isHeader)
            Spacer()
            NotchSettingsChrome.doneButton { model.showingQuickSettings = false }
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
    /// Brief: the daily summary time whose hour list is open.
    var picking: NotchBriefSlot?
    /// Brief: the working hours and chosen Brief times, in place of the service's.
    var hours: UserHours?
    /// Voice: the voice list is open.
    var choosingVoice = false
    /// General: the note a third tab pressed at the cap shows.
    var tabsBlockedNote: String?
    /// Google: the account state to show, in place of the service's.
    var google: NotchGoogleModel?
    /// Models: the page to open on, in place of the one last left.
    var modelsPage: NotchModelsPage?
    /// Advanced: the groups open, in place of none.
    var advancedOpen: Set<NotchAdvancedGroup> = []
    /// Apps: the platform state to show, in place of the service's.
    var apps: PlatformsModel?
    /// Apps: the platform whose chat list is open.
    var appsPicking: String?
}

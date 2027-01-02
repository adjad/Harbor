import SwiftUI

// Setup's "You" step: who the person is, so the notch shows the tabs that suit
// them. One local choice that drives only the tab strip and the Ideate variant
// (WildcardTabs.swift), applied the moment it is clicked: the notch's strip and
// Settings' Tabs row follow at once (harborWildcardTabsChanged). Skipping keeps what the strip already is (Meet and
// Study). It asks for no permission, and Meet's microphone is left for the
// moment a meeting starts.

struct OnboardingCustomizeStep: View {
    @State private var group: QuaysidePersonaGroup?
    @State private var persona: QuaysidePersona?
    @State private var tabs: [NotchTab]
    @State private var kind: IdeateKind
    @State private var changing = false
    /// Set when a third tab is pressed at the cap; cleared by the next change.
    @State private var blockedNote: String?

#if HARBOR_NOTCH_QA
    init(qaInitiallyChanging: Bool = false, qaTriggerBlockedTab: NotchTab? = nil) {
        let saved = QuaysidePersonaStore.persona()
        let initialTabs = WildcardTabs.chosen()
        _persona = State(initialValue: saved)
        _group = State(initialValue: saved?.group)
        _tabs = State(initialValue: initialTabs)
        _kind = State(initialValue: QuaysidePersonaStore.ideateKind())
        _changing = State(initialValue: qaInitiallyChanging)
        _blockedNote = State(initialValue: qaTriggerBlockedTab.flatMap { WildcardTabs.press($0, in: initialTabs).blockedNote })
    }
#else
    init() {
        let saved = QuaysidePersonaStore.persona()
        _persona = State(initialValue: saved)
        _group = State(initialValue: saved?.group)
        _tabs = State(initialValue: WildcardTabs.chosen())
        _kind = State(initialValue: QuaysidePersonaStore.ideateKind())
    }
#endif

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            OnboardingHeading(title: "Tailor your tabs",
                              subtitle: "Harbor adds one or two tabs to \(DisplayGeometry.shared.layout.placeName) to suit you. "
                                  + "It's one choice kept on this Mac, "
                                  + "and you can change it any time in Settings. Skip it to keep the tabs you have.")
            // Two by two in the wider window, so every choice shows without scrolling (2026-12-17);
            // the chosen group's second question sits under the grid.
            Grid(alignment: .topLeading, horizontalSpacing: 10, verticalSpacing: 0) {
                ForEach(Self.pairs, id: \.self) { pair in
                    GridRow {
                        ForEach(pair, id: \.self) { item in groupCard(item) }
                        if pair.count == 1 { Color.clear.gridCellUnsizedAxes([.horizontal, .vertical]) }
                    }
                }
            }
            if let item = group, item.hasSubtypes { subtypes(item) }
            if persona != nil || WildcardTabs.wasChosen() { tabsCard.padding(.top, 8) }
        }
    }

    /// The groups two to a row, in their usual order.
    static var pairs: [[QuaysidePersonaGroup]] {
        let all = QuaysidePersonaGroup.allCases.map { $0 }
        return stride(from: 0, to: all.count, by: 2).map { Array(all[$0 ..< min($0 + 2, all.count)]) }
    }

    private func icon(_ group: QuaysidePersonaGroup) -> String {
        switch group {
        case .student: return "graduationcap"
        case .builder: return "hammer"
        case .meetings: return "person.2"
        case .manager: return "checklist"
        case .creator: return "pencil.and.outline"
        case .home: return "house"
        case .basics: return "square.grid.2x2"
        }
    }

    private func groupCard(_ item: QuaysidePersonaGroup) -> some View {
        let chosen = group == item
        return Button {
            group = item
            // The click itself changes the tabs; a second question, when the group
            // has one, then refines the answer (QuaysidePersonaStore.answer). Clicking the
            // group already chosen keeps the answer and any tabs changed by hand.
            if persona?.group != item, let leaf = QuaysidePersonaStore.answer(forGroup: item, current: persona) {
                apply(leaf)
            }
        } label: {
            OnboardingCard(icon: icon(item), title: item.title, detail: item.subtitle, fillsHeight: true) {
                Image(systemName: chosen ? "checkmark.circle.fill" : "circle")
                    .foregroundStyle(chosen ? OnboardingPalette.mint : Theme.textMuted)
                    .accessibilityHidden(true)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }

    private func subtypes(_ item: QuaysidePersonaGroup) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(item.leaves, id: \.self) { leaf in
                let chosen = persona == leaf
                Button { apply(leaf) } label: {
                    HStack(spacing: 8) {
                        Image(systemName: chosen ? "largecircle.fill.circle" : "circle")
                            .font(.system(size: 12))
                            .foregroundStyle(chosen ? OnboardingPalette.mint : Theme.textMuted)
                            .accessibilityHidden(true)
                        Text(leaf.title).font(.system(size: 12.5))
                        Spacer(minLength: 0)
                    }
                    .padding(.horizontal, 12).padding(.vertical, 7)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(chosen ? 0.07 : 0.03)))
                    .overlay(RoundedRectangle(cornerRadius: 8).stroke(chosen ? Theme.chipStroke : Theme.hairline))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
            }
        }
        .padding(.bottom, 9)
    }

    // MARK: Tabs

    private var tabsCard: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(WildcardTabs.rowTitle).font(.system(size: 13, weight: .medium))
                Spacer()
                Button(changing ? "Done" : "Change") { changing.toggle() }
                    .buttonStyle(FirstRunButtonStyle())
            }
            Text(WildcardTabs.rowSubtitle)
                .font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
            OnboardingTabStripPreview(tabs: NotchTab.strip(wildcards: tabs))
            Text("\(WildcardTabs.stateLine(tabs)) \u{00B7} \(WildcardTabs.countText(tabs))")
                .font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            if changing { changeList }
            if tabs.contains(.study) { note("cloud", WildcardTabs.studyDisclosure) }
            if tabs.contains(.meet) { note("mic.slash", WildcardTabs.meetNote) }
            if tabs.contains(.ideate) { note("folder", WildcardTabs.ideateNote) }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.white.opacity(0.04)))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.hairline))
    }

    private var changeList: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(WildcardTabs.candidates, id: \.self) { tab in
                let on = tabs.contains(tab)
                let blocked = !on && !WildcardTabs.canAdd(tab, to: tabs)
                Button { press(tab) } label: {
                    HStack(spacing: 8) {
                        Image(systemName: on ? "checkmark.square.fill" : "square")
                            .font(.system(size: 13))
                            .foregroundStyle(on ? OnboardingPalette.mint : Theme.textMuted)
                            .accessibilityHidden(true)
                        Text(tab.title).font(.system(size: 12.5, weight: .medium))
                        Text(WildcardTabs.summary(tab)).font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 3)
                    .opacity(blocked ? 0.45 : 1)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(blocked ? WildcardTabs.blockedNote(for: tab) : WildcardTabs.chipHint(tab, in: tabs))
                .accessibilityLabel(tab.title)
                .accessibilityValue(WildcardTabs.chipValue(tab, in: tabs))
                .accessibilityHint(WildcardTabs.chipHint(tab, in: tabs))
                .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
            }
            if let note = blockedNote {
                Text(note).font(.system(size: 11.5, weight: .medium)).foregroundStyle(Theme.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if tabs.contains(.ideate) { ideateVariants }
        }
        .padding(.top, 2)
    }

    private var ideateVariants: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Ideate starts in").font(.system(size: 12, weight: .medium)).padding(.top, 6)
            HStack(spacing: 6) {
                ForEach(IdeateKind.allCases, id: \.self) { option in
                    Button(option.title) {
                        kind = option
                        QuaysidePersonaStore.setIdeateKind(option)
                    }
                    .buttonStyle(FirstRunButtonStyle(primary: kind == option))
                    .accessibilityAddTraits(kind == option ? [.isButton, .isSelected] : .isButton)
                }
            }
        }
    }

    private func note(_ symbol: String, _ text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: symbol).font(.system(size: 11)).foregroundStyle(Theme.textMuted).accessibilityHidden(true)
            Text(text).font(.system(size: 11.5)).foregroundStyle(Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func apply(_ leaf: QuaysidePersona) {
        persona = leaf
        blockedNote = nil
        QuaysidePersonaStore.choose(leaf)
        tabs = WildcardTabs.chosen()
        if let suggested = leaf.ideateKind { kind = suggested }
    }

    /// A press either changes the tabs or, at the cap, says what to do: never nothing.
    private func press(_ tab: NotchTab) {
        let result = WildcardTabs.press(tab, in: tabs)
        blockedNote = result.blockedNote
        if result.blockedNote == nil { tabs = WildcardTabs.set(result.tabs) }
    }
}

/// The notch's tab strip, drawn small: Ask · Brief · Day and the chosen tabs.
/// Ask is shown selected, as the notch opens on it.
struct OnboardingTabStripPreview: View {
    let tabs: [NotchTab]
    /// The tab drawn chosen (the tour's pictures pick their own).
    var selected: Int = 0

    var body: some View {
        HStack(spacing: 2) {
            ForEach(Array(tabs.enumerated()), id: \.offset) { index, tab in
                Text(tab.title).font(.system(size: 11.5, weight: index == selected ? .semibold : .regular))
                    .foregroundStyle(index == selected ? Color.black : Theme.textSecondary)
                    .padding(.horizontal, 10).padding(.vertical, 3)
                    .background(Capsule().fill(index == selected ? Color.white : .clear))
            }
        }
        .padding(2)
        .background(Capsule().fill(Color.black))
        .overlay(Capsule().stroke(Theme.chipStroke))
        .fixedSize()
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Tabs: " + tabs.map(\.title).joined(separator: ", "))
    }
}

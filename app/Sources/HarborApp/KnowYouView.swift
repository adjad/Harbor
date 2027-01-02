import SwiftUI
import AppKit

/// "Getting to know you" in the notch: four questions, every one optional,
/// saved as you go, under a minute. The copy and order live in KnowYouFlow.swift;
/// this file draws them on the notch's black surface in the panel's own idiom
/// (chips, hairlines, the orb) so it feels like Harbor asking, not a form.
///
/// Comfort is a design input here, not a tone: the reason for each question is
/// shown with it and is exactly what Harbor will do with the answer; the header
/// always says where the answers live; Not now, Skip and Continue are on every
/// question (Back from the second on); and the last screen shows the answers
/// already at work.
@MainActor
final class KnowYouModel: ObservableObject {
    @Published var flow = KnowYouFlow()
    @Published var profile = UserProfile()
    /// The name the service has kept. The field may hold a suggestion that was
    /// never saved (or a typed name that was skipped); the summary greets only this.
    @Published private(set) var savedName = ""
    @Published var preview: [String] = []
    @Published var status = ProfileStatus()
    @Published var loaded = false
    @Published var busy = false
    @Published var error = ""
    @Published var goalDraft = ""
    /// The hours step: prefilled, so most people just continue.
    @Published var hours = UserHours()
    private var savedHours = UserHours()
    /// The service didn't answer the first read. The flow stays hidden behind a
    /// Retry, so a failed load never shows (or saves) default answers.
    @Published var loadFailed = false

    private let client: HarborClient
    /// Called when the flow ends, with a short notice for the panel or nil.
    var onClose: (String?) -> Void = { _ in }
    /// "Show my brief" on the last screen.
    var onShowBrief: () -> Void = {}
    /// Set once the flow has reported its ending to the service (Later,
    /// Done, or leaving), so one gesture can never count twice.
    private var ended = false

    init(client: HarborClient) { self.client = client }

    func load() async {
        guard !loaded else { return }
        loadFailed = false
        guard let envelope = await client.profile() else {
            loadFailed = true
            error = "Harbor's service isn't answering yet."
            return
        }
        error = ""
        profile = envelope.profile
        savedName = envelope.profile.name
        preview = envelope.preview
        status = envelope.status
        // Hours that can't be read aren't asked about, so saved ones can't be overwritten.
        let readHours = await client.userHours()
        if let readHours { hours = readHours; savedHours = readHours }
        flow = KnowYouFlow.resume(for: envelope.profile, hoursSet: readHours?.isSet ?? true)
        if profile.name.isEmpty {
            profile.name = UserProfile.suggestedName(fullName: NSFullUserName())
        }
        loaded = true
    }

    /// Read the profile again for the setup window, which keeps this model while
    /// Harbor runs: answers changed since (the notch's /about, Memory › About you)
    /// show, and Continue never sends back the ones read last time. A fresh opening
    /// is a fresh flow, so an earlier Done or Not now no longer holds its buttons.
    /// Not while a save is under way.
    func reload() async {
        guard !busy else { return }
        loaded = false
        ended = false
        await load()
    }

    // MARK: Moving

    func back() { error = ""; flow.back() }
    /// Leave this answer unsaved and move on. On the last question that is the
    /// summary, which shows only what was saved.
    func skip() {
        error = ""
        if flow.step == .hours { hours = savedHours }  // Skip keeps what's saved, not the pickers.
        flow.advance()
    }

    /// Not now: close the questions and say where they are. Answers already
    /// saved stay saved; the service counts it as Later.
    func notNow() async {
        guard !busy, !ended else { return }
        ended = true
        busy = true
        let saved = await client.dismissProfile() != nil
        busy = false
        // Best effort: a down service just means Harbor may ask again.
        onClose(saved ? KnowYouNotice.notNow : KnowYouNotice.notNowUnsaved)
    }

    /// The panel moved on (a tab, the X) before Done. Nothing answered is lost;
    /// the service counts it as Later, so it offers once more in a few days.
    /// Reaching the last screen counts as complete even if Done wasn't pressed.
    /// It never calls onClose: the panel has already dropped this flow.
    func leave() async {
        guard !ended else { return }
        ended = true
        // Left while the profile was still loading: still a Later, so Harbor's own
        // offer waits its few days instead of coming back at the next panel
        // close. But not when the load failed: the service wasn't answering (a
        // cold launch), the person never saw a question, and each dismissal
        // spends one of the two automatic offers (profile.dismiss bumps
        // dismiss_count every time, finished profile or not).
        guard loaded else {
            if !loadFailed { _ = await client.dismissProfile() }
            return
        }
        if flow.isDone {
            _ = await client.completeProfile()
        } else if profile.completedAt == nil {
            _ = await client.dismissProfile()
        }
    }

    func saveAndContinue() async {
        guard canContinue, !busy, !ended else { return }
        if flow.step == .goals { addGoal() }
        busy = true
        defer { busy = false }
        if flow.step == .hours {
            let saved = await client.saveUserHours(hours)
            if let kept = saved.hours {
                hours = kept
                savedHours = kept
                error = ""
                flow.advance()
            } else {
                error = saved.error ?? "Couldn't save your hours. They're still here; try again."
            }
            return
        }
        let result = await client.patchProfile(profile.patch(for: flow.step))
        if let envelope = result.envelope {
            apply(envelope, step: flow.step)
            error = ""
            if flow.step == .goals { goalDraft = "" }
            flow.advance()
        } else {
            error = result.error ?? "Couldn't save that just now. Your answer is still here; try again."
        }
    }

    func finish() async {
        guard !busy, !ended else { return }
        busy = true
        defer { busy = false }
        guard let envelope = await client.completeProfile() else {
            error = "Couldn't save that just now. Your answers are still here; try Done again."
            return
        }
        ended = true
        profile = envelope.profile
        preview = envelope.preview
        status = envelope.status
        onClose(KnowYouNotice.thanks(name: profile.name))
    }

    func showBrief() async {
        guard !busy, !ended else { return }
        busy = true
        defer { busy = false }
        // Same as Done: if the answers weren't saved, say so and stay here,
        // or the questionnaire would quietly come back later.
        guard let envelope = await client.completeProfile() else {
            error = "Couldn't save that just now. Your answers are still here; try again."
            return
        }
        ended = true
        profile = envelope.profile
        preview = envelope.preview
        status = envelope.status
        onShowBrief()
    }

    private func apply(_ envelope: ProfileEnvelope, step: KnowYouStep) {
        let saved = envelope.profile
        switch step {
        case .name: profile.name = saved.name; savedName = saved.name
        case .goals: profile.goals = saved.goals
        case .tone: profile.tone = saved.tone; profile.detail = saved.detail
        default: break
        }
        profile.completedAt = saved.completedAt
        profile.updatedAt = saved.updatedAt
        preview = envelope.preview
        status = envelope.status
    }

    // MARK: Goals

    func addGoal() {
        let text = goalDraft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        if profile.goals.count < 5, !profile.goals.contains(where: { $0.caseInsensitiveCompare(text) == .orderedSame }) {
            profile.goals.append(text)
        }
        goalDraft = ""
    }

    func removeGoal(_ goal: String) { profile.goals.removeAll { $0 == goal } }

    var canContinue: Bool {
        switch flow.step {
        case .name: return !profile.name.trimmingCharacters(in: .whitespaces).isEmpty
        case .goals: return !profile.goals.isEmpty || !goalDraft.trimmingCharacters(in: .whitespaces).isEmpty
        case .tone: return true
        case .hours: return hours.canSave
        default: return false
        }
    }

    /// The last screen: what the answers now do, the hours only if they were saved.
    var summaryLines: [String] { preview + (hours.isSet ? [hours.summaryLine(h24: HarborClock.uses24Hour(.autoupdatingCurrent))] : []) }
}

struct KnowYouView: View {
    @ObservedObject var model: KnowYouModel
    /// In the onboarding window, whose footer has Skip for now and moves between
    /// steps: no Not now here, and no Show my brief (the notch isn't open).
    var inWindow = false
    @FocusState private var focused: Bool
    @State private var breathe = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            progressRow
            if model.loadFailed {
                Text(model.error).font(textFont(12.5)).foregroundStyle(Theme.textSecondary)
                HStack(spacing: 10) {
                    if !inWindow {
                        Button("Not now") { Task { await model.notNow() } }
                            .buttonStyle(.plain).font(textFont(12)).foregroundStyle(Theme.textMuted)
                    }
                    Spacer()
                    primaryButton("Retry") { Task { await model.load(); focused = true } }
                }
            } else if !model.loaded {
                ProcessingRow(label: "One moment…")
            } else {
                question
                if !model.error.isEmpty {
                    Text(model.error).font(textFont(11)).foregroundStyle(Theme.bad)
                }
                footer
            }
        }
        .padding(.top, 12)
        .task { await model.load(); await refocus() }
        .onAppear { if !reduceMotion { breathe = true } }
        .onChange(of: model.flow) { _, _ in Task { await refocus() } }
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.18), value: model.flow)
    }

    /// The new field is not in the hierarchy until the step's animation lands, so
    /// hop a beat before asking for focus.
    private func refocus() async {
        try? await Task.sleep(nanoseconds: 120_000_000)
        focused = true
    }

    // MARK: Progress

    // The row keeps one geometry across steps: the label is sized by its
    // widest string (hidden underneath), so the track never changes width when
    // "Getting to know you" becomes "1 of 3"; the fill is a full-width capsule
    // scaled from the left, so nothing is recomputed from a GeometryReader
    // mid-animation; and the row opts out of the panel's step animation, so
    // only the fill moves, and only when progress changes.
    private var progressRow: some View {
        HStack(spacing: 8) {
            Text(progressLabelWidest).hidden()
                .overlay(alignment: .leading) { Text(progressLabel).lineLimit(1) }
                .font(textFont(11, weight: .semibold)).monospacedDigit()
                .foregroundStyle(Theme.textSecondary).textCase(.uppercase)
                .fixedSize()
                .accessibilityHidden(true)
            ZStack(alignment: .leading) {
                Capsule().fill(Theme.chipFill)
                Capsule().fill(inWindow ? OnboardingPalette.mint : Color.white.opacity(0.85))
                    .scaleEffect(x: max(0.001, model.flow.progress), y: 1, anchor: .leading)
                    .animation(reduceMotion ? nil : .easeInOut(duration: 0.25), value: model.flow.progress)
            }
            .frame(height: 3)
            .frame(maxWidth: .infinity)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(progressLabel + ". Progress")
            .accessibilityValue("\(Int(model.flow.progress * 100)) percent")
            Label(model.status.whereItLives, systemImage: model.status.localOnly ? "lock.fill" : "cloud")
                .font(textFont(10.5)).foregroundStyle(Theme.textMuted)
                .fixedSize()
        }
        .transaction { $0.animation = nil }
    }

    private var progressLabel: String {
        if model.flow.isDone { return "Done" }
        let number = model.flow.questionNumber ?? 0
        return inWindow
            ? "Question \(number) of \(KnowYouFlow.questionCount)"
            : "Getting to know you · \(number) of \(KnowYouFlow.questionCount)"
    }

    /// The longest label the row can show, so the row is sized for it from the start.
    private var progressLabelWidest: String {
        inWindow ? "Question 4 of 4" : "Getting to know you · 4 of 4"
    }

    // MARK: Question

    @ViewBuilder private var question: some View {
        let step = model.flow.step
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 10) {
                if model.flow.isFirst || step == .done { orb.padding(.top, 2) }
                VStack(alignment: .leading, spacing: 5) {
                    Text(title(for: step)).font(textFont(17, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(inWindow && step == .name ? "Harbor uses this to greet you in Brief and Ask." : step.why)
                        .font(textFont(12.5)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            switch step {
            case .name: nameField
            case .goals:
                // Short displays: the footer must never be pushed off the panel.
                ScrollView(.vertical, showsIndicators: false) { goalsField }
                    .frame(maxHeight: 230)
            case .tone: toneField
            case .hours: UserHoursEditor(hours: $model.hours, scalesText: !inWindow)
            case .done: summary
            }
        }
    }

    /// The summary greets the person by the name they saved, never an unsaved suggestion.
    private func title(for step: KnowYouStep) -> String {
        guard step == .done else { return step.title }
        let name = model.savedName.trimmingCharacters(in: .whitespaces)
        return name.isEmpty ? "All set. Thank you!" : "All set, \(name). Thank you!"
    }

    private var nameField: some View {
        TextField(KnowYouStep.name.placeholder, text: $model.profile.name)
            .textFieldStyle(.plain)
            .font(textFont(17)).foregroundStyle(Theme.textPrimary)
            .focused($focused)
            .onSubmit { Task { await model.saveAndContinue() } }
            .padding(.vertical, 9).padding(.horizontal, 12)
            .background(RoundedRectangle(cornerRadius: 12).fill(Theme.chipFill))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.chipStroke, lineWidth: 1))
    }

    // Select all that apply: a grid of cards, each with what it covers. A
    // picked card turns white. Past five, unpicked cards simply do not light up.
    private var goalsField: some View {
        VStack(alignment: .leading, spacing: 10) {
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)],
                      alignment: .leading, spacing: 8) {
                ForEach(KnowYouChips.focusAreas) { area in focusCard(area) }
            }
            HStack(spacing: 8) {
                Text(pickedLine).font(textFont(10.5)).foregroundStyle(Theme.textMuted)
                Spacer()
            }
            ForEach(model.profile.customGoals, id: \.self) { goal in
                listRow(goal) { model.removeGoal(goal) }
            }
            if model.profile.goals.count < KnowYouChips.maxGoals {
                HStack(spacing: 8) {
                    field($model.goalDraft, placeholder: KnowYouStep.goals.placeholder, submit: model.addGoal)
                    smallButton("Add", action: model.addGoal)
                        .disabled(model.goalDraft.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
    }

    private var pickedLine: String {
        let count = model.profile.goals.count
        if count == 0 { return "Tap everything that fits." }
        if count >= KnowYouChips.maxGoals { return "Five picked. Unpick one to choose another." }
        return "\(count) picked. Up to five."
    }

    private func focusCard(_ area: FocusArea) -> some View {
        let on = model.profile.hasFocus(area)
        let full = !on && model.profile.goals.count >= KnowYouChips.maxGoals
        return Button { model.profile.toggleFocus(area) } label: {
            HStack(alignment: .top, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(area.title).font(textFont(12.5, weight: .semibold))
                    Text(area.detail).font(textFont(10.5)).opacity(0.75)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
                Image(systemName: on ? "checkmark.circle.fill" : "circle")
                    .font(textFont(12, weight: .semibold))
                    .opacity(on ? 1 : 0.5)
            }
            .foregroundStyle(on ? Color.black : Theme.textSecondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10).padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 10).fill(on ? Color.white : Theme.chipFill))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(on ? Color.clear : Theme.chipStroke, lineWidth: 1))
            .contentShape(RoundedRectangle(cornerRadius: 10))
            .opacity(full ? 0.55 : 1)
        }
        .buttonStyle(.plain)
        .help(full ? "Five picked already" : area.goal)
        .accessibilityLabel("\(area.title). \(area.detail)")
        .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
    }

    private var toneField: some View {
        VStack(alignment: .leading, spacing: 12) {
            choiceGroup("Tone", options: KnowYouChips.tones, selection: $model.profile.tone)
            choiceGroup("Length", options: KnowYouChips.details, selection: $model.profile.detail)
        }
    }

    private func choiceGroup(_ label: String, options: [(value: String, label: String, detail: String)],
                             selection: Binding<String>) -> some View {
        KnowYouChoiceRow(label: label, options: options, selection: selection, font: textFont)
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 7) {
            ForEach(Array(model.summaryLines.enumerated()), id: \.offset) { _, line in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "checkmark").font(textFont(10, weight: .bold)).foregroundStyle(Theme.textSecondary)
                    Text(line).font(textFont(12.5)).foregroundStyle(Theme.textPrimary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Theme.chipFill))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Theme.chipStroke, lineWidth: 1))
    }

    // MARK: Footer

    private var footer: some View {
        HStack(spacing: 10) {
            switch model.flow.step {
            case .done:
                chipButton("Change something", icon: "chevron.left") { model.back() }
                Spacer()
                if !inWindow {
                    chipButton("Show my brief", icon: "sun.max") { Task { await model.showBrief() } }
                        .help("Compose a brief now, with this in it")
                }
                primaryButton("Done") { Task { await model.finish() } }
            default:
                if model.flow.canGoBack {
                    chipButton("Back", icon: "chevron.left") { model.back() }
                }
                if !inWindow {
                    Button("Not now") { Task { await model.notNow() } }
                        .buttonStyle(.plain).font(textFont(12)).foregroundStyle(Theme.textMuted)
                        .help("Close the questions; what you answered is kept. Type /about any time.")
                }
                Spacer()
                Button(inWindow ? "Skip question" : "Skip") { model.skip() }
                    .buttonStyle(.plain).font(textFont(12)).foregroundStyle(Theme.textMuted)
                    .help(model.flow.isLastQuestion ? "Leave this one unanswered and finish" : "Leave this one unanswered")
                primaryButton(model.flow.isLastQuestion ? "Finish" : "Continue") { Task { await model.saveAndContinue() } }
                    .disabled(!model.canContinue)
            }
        }
        .disabled(model.busy)
    }

    // MARK: Pieces

    /// In the notch the text follows the Text size setting; the onboarding
    /// window keeps its own sizes, like the rest of that window.
    private func textFont(_ size: CGFloat, weight: Font.Weight = .regular) -> Font {
        inWindow ? Font.system(size: size, weight: weight) : Font.harbor(size: size, weight: weight)
    }

    private func field(_ text: Binding<String>, placeholder: String, submit: @escaping () -> Void) -> some View {
        TextField(placeholder, text: text)
            .textFieldStyle(.plain)
            .font(textFont(13)).foregroundStyle(Theme.textPrimary)
            .onSubmit(submit)
            .padding(.vertical, 7).padding(.horizontal, 10)
            .background(RoundedRectangle(cornerRadius: 10).fill(Theme.chipFill))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.chipStroke, lineWidth: 1))
    }

    private func listRow(_ text: String, remove: @escaping () -> Void) -> some View {
        HStack(spacing: 8) {
            Text(text).font(textFont(13)).foregroundStyle(Theme.textPrimary).lineLimit(2)
            Spacer(minLength: 8)
            Button(action: remove) {
                Image(systemName: "xmark").font(textFont(9, weight: .bold)).foregroundStyle(Theme.textMuted)
                    .frame(width: Theme.iconButtonSize, height: Theme.iconButtonSize)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain).help("Remove").accessibilityLabel("Remove \(text)")
            // The 24 pt hit area overhangs the row's padding, so the row is no taller than before.
            .padding(-3)
        }
        .padding(.horizontal, 10).padding(.vertical, 6)
        .background(RoundedRectangle(cornerRadius: 10).fill(Theme.chipFill))
    }

    @ViewBuilder private func primaryButton(_ title: String, action: @escaping () -> Void) -> some View {
        if inWindow {
            Button(title, action: action)
                .buttonStyle(FirstRunButtonStyle(primary: true))
                .keyboardShortcut(.defaultAction)
        } else {
            Button(action: action) {
                Text(title).font(textFont(12.5, weight: .semibold)).foregroundStyle(Color.black)
                    .padding(.horizontal, 14).padding(.vertical, 6)
                    .background(Capsule().fill(Color.white))
            }
            .buttonStyle(.plain)
            .keyboardShortcut(.defaultAction)
        }
    }

    private func chipButton(_ title: String, icon: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label(title, systemImage: icon)
                .font(textFont(11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                .padding(.horizontal, 10).padding(.vertical, 5)
                .background(Capsule().fill(Theme.chipFill))
                .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
        }
        .buttonStyle(.plain)
    }

    private func smallButton(_ title: String, action: @escaping () -> Void) -> some View {
        Button(title, action: action)
            .buttonStyle(.plain)
            .font(textFont(11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
            .padding(.horizontal, 10).padding(.vertical, 6)
            .background(Capsule().fill(Theme.chipFill))
            .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
    }

    @ViewBuilder private var orb: some View {
        if inWindow {
            DaybreakMark(size: 22)
        } else {
            Circle()
                .fill(Theme.orb)
                .frame(width: 22, height: 22)
                .scaleEffect(breathe ? 1.1 : 0.94)
                .opacity(breathe ? 1.0 : 0.85)
                .shadow(color: .white.opacity(0.12), radius: 5)
                .animation(reduceMotion ? nil : .easeInOut(duration: 4).repeatForever(autoreverses: true), value: breathe)
        }
    }
}

/// One "How should I talk to you?" row (Tone, Length): its cards are one height and
/// top-aligned, however many lines each description takes (0.2.2, owner screenshot: the
/// one-line "Straight to the point" card was shorter and centred beside two-line ones).
/// `cardHeights` reports each card's laid-out height, for FirstRunSetupChecks.
struct KnowYouChoiceRow: View {
    let label: String
    let options: [(value: String, label: String, detail: String)]
    @Binding var selection: String
    let font: (CGFloat, Font.Weight) -> Font
    var cardHeights: (([CGFloat]) -> Void)? = nil
    @State private var heights: [String: CGFloat] = [:]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(label).font(font(11, .semibold)).foregroundStyle(Theme.textSecondary).textCase(.uppercase)
            HStack(alignment: .top, spacing: 8) {
                ForEach(options, id: \.value) { option in
                    let on = selection == option.value
                    Button { selection = option.value } label: {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(option.label).font(font(12.5, .medium))
                            Text(option.detail).font(font(10.5, .regular)).opacity(0.75)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .foregroundStyle(on ? Color.black : Theme.textSecondary)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                        .padding(.horizontal, 10).padding(.vertical, 8)
                        .background(RoundedRectangle(cornerRadius: 10).fill(on ? Color.white : Theme.chipFill))
                        .overlay(RoundedRectangle(cornerRadius: 10).stroke(on ? Color.clear : Theme.chipStroke, lineWidth: 1))
                        .contentShape(RoundedRectangle(cornerRadius: 10))
                        .background(GeometryReader { proxy in
                            Color.clear.onAppear { report(option.value, proxy.size.height) }
                                .onChange(of: proxy.size.height) { _, height in report(option.value, height) }
                        })
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func report(_ value: String, _ height: CGFloat) {
        guard let cardHeights else { return }
        heights[value] = height
        if heights.count == options.count { cardHeights(options.compactMap { heights[$0.value] }) }
    }
}

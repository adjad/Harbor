import SwiftUI

/// Schedule (formerly Brief): Daily Summary times, Brief refresh schedule (with the
/// 24-hour grid hidden unless Custom times is chosen), working and quiet hours
/// (unified auto-save), calendar sync, and a compact row opening Text me alerts.
struct NotchSettingsSchedule: View {
    /// The host passes every section the same things; the Brief rows read only
    /// the settings loader and the service.
    let model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool

    /// The Daily Summary time whose hour list is open.
    @State private var picking: NotchBriefSlot?
    /// The working hours and chosen Brief times; nil until the service says.
    /// Starts from the ones the service last confirmed this launch
    /// (SettingsLoader.lastUserHours), so the Brief updates row and its hour grid
    /// are in the first frame instead of growing the panel as the read lands.
    @State private var hours: UserHours?
    @State private var briefTimesError: String?
    @State private var briefTimesSaving = false

    /// Working hours, days and quiet hours as changed here and not saved yet;
    /// nil when nothing differs from what the service holds.
    @State private var hoursEdit: UserHours?
    @State private var hoursSaving = false
    @State private var hoursChecking = false
    @State private var hoursError: String?
    @State private var debounceTask: Task<Void, Never>?
    /// Bumped when either save starts. The kept hours show from the first frame,
    /// so a save can start before the open-time read lands; that read is older
    /// than the save and is dropped when this moved while it was out.
    @State private var saveGeneration = 0
    @State private var briefTimesGeneration = 0
    @State private var hoursGeneration = 0
    /// Whether this open has heard from the service. The kept hours are only shown
    /// until then: a change made from them could send back values another surface
    /// (About you, an Ask tool) has replaced since, so the controls wait for the read.
    @State private var confirmedThisOpen: Bool

    @State private var calendarOn: Bool
    /// Seeded from the list read the last time the section opened (in memory
    /// only), so the calendar picker is in the first frame when the sync is on.
    @State private var calendarChoices: [DayCalendarChoice]
    @State private var calendarSelection: String
    @State private var calendarMessage: String?
    @State private var calendarTurning = false
    /// Bumped by every calendar change made here, so a list read that started
    /// before one is dropped instead of putting the older state back.
    @State private var calendarEdits = 0
    @State private var page: NotchSchedulePage

    @MainActor
    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        _picking = State(initialValue: preset.picking)
        _hours = State(initialValue: preset.hours ?? (refreshes ? settings.lastUserHours : nil))
        _confirmedThisOpen = State(initialValue: !refreshes || preset.hours != nil)
        _calendarOn = State(initialValue: refreshes ? DayCalendarSyncSettings.isEnabled() : false)
        let kept = refreshes ? Self.keptCalendars : nil
        _calendarChoices = State(initialValue: kept?.choices ?? [])
        _calendarSelection = State(initialValue: kept?.selection ?? "")
        _page = State(initialValue: preset.schedulePage)
    }

    /// The writable calendars and the chosen one as last read here, for the app's
    /// lifetime only; every open reads them again (loadCalendars).
    @MainActor private static var keptCalendars: (choices: [DayCalendarChoice], selection: String)?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            switch page {
            case .overview:
                NotchSettingsChrome.card {
                    dailySummaryRow
                    NotchSettingsChrome.hairline
                    briefUpdatesRow.disabled(!confirmedThisOpen)
                }
                NotchSettingsChrome.groupTitle("Your hours")
                NotchSettingsChrome.card { yourHoursRows.disabled(!confirmedThisOpen && hours != nil) }
                NotchSettingsChrome.groupTitle("Calendar & alerts")
                NotchSettingsChrome.card {
                    calendarRows
                    NotchSettingsChrome.hairline
                    textMeLinkRow
                }
            case .textMe:
                NotchSettingsChrome.backButton("Schedule") { page = .overview }
                NotchSettingsChrome.card { NotchSettingsTextMe(refreshes: refreshes) }
            }
        }
        .onChange(of: settings.briefTimesPending) { _, pending in if pending { picking = nil } }
        .onReceive(NotificationCenter.default.publisher(for: DayCalendarSyncSettings.changed)) { _ in
            guard refreshes else { return }
            calendarOn = DayCalendarSyncSettings.isEnabled()
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsNavigate)) { note in
            guard let route = note.object as? QuickSettingsRoute, route.section == .schedule else { return }
            page = route.schedulePage
        }
        .onReceive(NotificationCenter.default.publisher(for: .harborSettingsSectionChanged)) { _ in
            page = .overview
        }
        // Every confirmed read or save is kept for the next open.
        .onChange(of: hours) { _, confirmed in
            if refreshes, let confirmed { settings.rememberUserHours(confirmed) }
        }
        .task {
            guard refreshes else { return }
            await loadCalendars()
            // Read on every open, also when the kept hours are showing. A failed
            // read keeps what is shown, as Check does, and a save started or
            // finished meanwhile wins over it.
            let generation = saveGeneration
            let read = await HarborClient().userHours()
            guard generation == saveGeneration, !briefTimesSaving, !hoursSaving else { return }
            if let read {
                hours = read
                confirmedThisOpen = true
            } else if !confirmedThisOpen {
                // Unconfirmed kept hours give way to Check, as before they were kept.
                hours = nil
            }
        }
    }

    // MARK: Daily summary

    @ViewBuilder private var dailySummaryRow: some View {
        NotchSettingsRow("Daily summary", help: QuickSettingsText.dailySummaryHelp) {
            Text(QuickSettingsText.brief(pending: settings.briefTimesPending, confirmed: settings.briefTimes != nil))
        } control: {
            if let times = settings.briefTimes {
                HStack(spacing: 4) {
                    timePill(times.morning, slot: .morning)
                    timePill(times.evening, slot: .evening)
                }
                .disabled(settings.briefTimesPending)
            } else {
                NotchSettingsChrome.pill("Check") { Task { await settings.refreshBriefTimes() } }
                    .disabled(settings.briefTimesPending)
            }
        }
        if let slot = picking, let times = settings.briefTimes {
            hourList(slot, current: slot == .morning ? times.morning : times.evening)
        }
    }

    // Each pill names its run. Two pills led by "AM" and "PM" side by side read
    // as the old AM/PM switch, when both briefs actually run.
    private func timePill(_ hour: Int, slot: NotchBriefSlot) -> some View {
        let label = QuickSettingsText.pill(hour)
        let open = picking == slot
        return Button { picking = open ? nil : slot } label: {
            HStack(spacing: 5) {
                Text(slot == .morning ? "Morning" : "Evening").foregroundStyle(Theme.textSecondary)
                Text("\(label.time) \(label.period)").foregroundStyle(Theme.textPrimary).monospacedDigit()
            }
            .font(.harbor(.body))
            .padding(.horizontal, 9).padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 8).fill(open ? Theme.controlFill : Theme.chipFill))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(open ? Theme.textSecondary : Theme.chipStroke, lineWidth: 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(slot == .morning ? "Morning" : "Evening") summary, \(QuickSettingsText.hourLabel(hour))")
        .accessibilityHint(open ? "Closes the time list" : "Shows the times to choose from")
    }

    private func hourList(_ slot: NotchBriefSlot, current: Int) -> some View {
        let hours = slot == .morning ? Array(0..<12) : Array(12..<24)
        return LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 6), spacing: 4) {
            ForEach(hours, id: \.self) { hour in
                let chosen = hour == current
                Button {
                    picking = nil
                    if chosen { return }
                    if slot == .morning { settings.setBriefTimes(morning: hour) } else { settings.setBriefTimes(evening: hour) }
                } label: {
                    Text(QuickSettingsText.pill(hour).time).monospacedDigit()
                        .font(.harbor(.body, weight: chosen ? .semibold : .regular))
                        .foregroundStyle(chosen ? Color.black : Theme.textPrimary)
                        .frame(maxWidth: .infinity).padding(.vertical, 4)
                        .background(RoundedRectangle(cornerRadius: 7).fill(chosen ? Theme.textPrimary : Theme.chipFill))
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(QuickSettingsText.hourLabel(hour))
                .accessibilityAddTraits(chosen ? .isSelected : [])
            }
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.top, 2).padding(.bottom, 11)
        .disabled(settings.briefTimesPending)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(slot == .morning ? "Morning summary times" : "Evening summary times")
    }

    // MARK: Brief updates

    /// How often the Brief updates: on Automatic it follows the working hours
    /// below; otherwise at the hours chosen here.
    @ViewBuilder private var briefUpdatesRow: some View {
        let chosen = hours?.briefTimes
        NotchSettingsRow("Brief updates", help: QuickSettingsText.briefUpdatesHelp) {
            if let chosen {
                Text(QuickSettingsText.briefUpdates(chosen: UserHours.clockList(chosen, h24: Self.h24)))
            } else {
                Text(QuickSettingsText.briefUpdates(hours: hours.map {
                    "\(UserHours.clock($0.working.start, h24: Self.h24)) to \(UserHours.clock($0.working.end, h24: Self.h24))"
                }))
            }
        } control: {
            if let hours {
                HStack(spacing: 6) {
                    choiceChip("Automatic", chosen: chosen == nil) { saveBriefTimes([]) }
                    choiceChip("Choose times", chosen: chosen != nil) {
                        if chosen == nil { saveBriefTimes(hours.suggestedBriefTimes) }
                    }
                }
                .disabled(briefTimesSaving)
            }
        }
        if let error = briefTimesError {
            NotchSettingsChrome.note(error, tone: .bad)
        }
        if let hours, hours.briefTimes != nil {
            briefHourGrid(hours)
            if let chosen, chosen.count >= hours.maxBriefTimes {
                Text("Up to \(hours.maxBriefTimes) a day. Turn one off to choose another.")
                    .font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
            }
        }
    }

    private var textMeLinkRow: some View {
        NotchSettingsRow("Text me alerts",
                         help: "Send reminders, deadlines, meetings, and urgent alerts to your phone via Messages.") {
            Text("Send urgent alerts and reminders via Messages")
        } control: {
            NotchSettingsChrome.pill("Manage") { page = .textMe }
                .accessibilityLabel("Manage Text me alerts")
        }
    }

    /// A morning line and an afternoon line, where they fit; four across where they
    /// don't. On Automatic it shows about when the day's updates fall, and pressing an
    /// hour starts choosing from there.
    private func briefHourGrid(_ hours: UserHours) -> some View {
        let start = hours.briefTimes ?? hours.suggestedBriefTimes
        return ViewThatFits(in: .horizontal) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 4) {
                    Text("AM").frame(width: 26, alignment: .leading)
                    ForEach(0..<12, id: \.self) { briefHourButton($0, hours: hours, start: start).frame(minWidth: 34) }
                }
                HStack(spacing: 4) {
                    Text("PM").frame(width: 26, alignment: .leading)
                    ForEach(12..<24, id: \.self) { briefHourButton($0, hours: hours, start: start).frame(minWidth: 34) }
                }
            }
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 4), spacing: 4) {
                ForEach(0..<24, id: \.self) { hour in
                    briefHourButton(hour, hours: hours, start: start, withPeriod: true)
                }
            }
        }
        .font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, start.count >= hours.maxBriefTimes ? 4 : 11)
        .disabled(briefTimesSaving)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Brief update times")
    }

    private func briefHourButton(_ hour: Int, hours: UserHours, start: [Int], withPeriod: Bool = false) -> some View {
        let minute = hour * 60
        let on = start.contains(minute)
        let picked = on && hours.briefTimes != nil
        var from = hours
        from.briefTimes = start
        let next = from.briefTimes(toggling: minute)
        return Button {
            if let next { saveBriefTimes(next) }
        } label: {
            Text(withPeriod ? QuickSettingsText.hourLabel(hour) : QuickSettingsText.hourLabel(hour).split(separator: " ").first.map(String.init) ?? "")
                .monospacedDigit()
                .font(.harbor(.body, weight: picked ? .semibold : .regular))
                .foregroundStyle(picked ? Color.black : Theme.textPrimary)
                .frame(maxWidth: .infinity).padding(.vertical, 3)
                .background(RoundedRectangle(cornerRadius: 7).fill(
                    picked ? Theme.textPrimary : on ? Color.white.opacity(0.24) : Theme.chipFill))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(next == nil)
        .accessibilityLabel(QuickSettingsText.hourLabel(hour))
        .accessibilityAddTraits(picked ? [.isButton, .isSelected] : .isButton)
    }

    private func saveBriefTimes(_ minutes: [Int]) {
        guard refreshes else { return }
        briefTimesSaving = true
        briefTimesError = nil
        saveGeneration += 1
        briefTimesGeneration += 1
        let generation = saveGeneration
        let myBriefGen = briefTimesGeneration
        Task {
            let reply = await HarborClient().saveBriefTimes(minutes)
            if myBriefGen == briefTimesGeneration { briefTimesSaving = false }
            guard generation == saveGeneration else { return }
            if let saved = reply.hours {
                hours = saved
                confirmedThisOpen = true
                settings.rememberUserHours(saved)
            } else {
                briefTimesError = reply.error
            }
        }
    }

    /// A pill that shows which of two is on.
    private func choiceChip(_ title: String, chosen: Bool, action: @escaping () -> Void) -> some View {
        NotchSettingsChrome.pill(title, primary: chosen, action: action)
            .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }

    // MARK: Your hours

    /// Working hours, their days and quiet hours (service/user_hours.py). Changes
    /// collect here and go to the service together on Save, as About you did.
    @ViewBuilder private var yourHoursRows: some View {
        if let shown = hoursEdit ?? hours {
            NotchSettingsRow("Working hours", help: "When Harbor plans your day and suggests times. "
                             + "On Automatic, the Brief updates across them.", detailLines: nil) {
                Text("When to plan your day and suggest times.")
            } control: {
                span(shown.working, name: "Working hours", start: 0...1410, end: 30...1440) { window in
                    edit { $0.working = window }
                }
            }
            NotchSettingsChrome.hairline
            NotchSettingsRow("Working days", help: "The days your working hours apply to.") {
                Text(Self.daysLine(shown.workingDays))
            } control: {
                dayButtons(shown.workingDays)
            }
            NotchSettingsChrome.hairline
            NotchSettingsRow("Quiet hours", help: "While they last, Harbor holds notifications and pop-ups until "
                             + "they end. Reminders you set still go off.", detailLines: nil) {
                Text(shown.quietIsOff ? "Harbor may notify you at any time."
                                      : "No notifications or pop-ups, roughly while you sleep. They wait until morning. Reminders you set still go off.")
            } control: {
                Toggle("Quiet hours", isOn: Binding(get: { !shown.quietIsOff }, set: { on in
                    edit { $0.quiet = on ? UserHours.defaultQuiet : UserHours.Window(start: 0, end: 0) }
                }))
                .toggleStyle(NotchSwitch())
            }
            if !shown.quietIsOff {
                NotchSettingsRow("Quiet from", help: "When quiet hours start and end. They may run past midnight.") {
                    Text("\(UserHours.clock(shown.quiet.start, h24: Self.h24)) to \(UserHours.clock(shown.quiet.end, h24: Self.h24))")
                } control: {
                    span(shown.quiet, name: "Quiet hours", start: 0...1410, end: 0...1410) { window in
                        edit { $0.quiet = window }
                    }
                }
            }
            NotchSettingsChrome.hairline
            NotchSettingsRow("Move offers", help: "At most one a day, only your own one-off events, and nothing "
                             + "moves until you confirm.", detailLines: nil) {
                Text("Offer to move an event that's outside my working hours")
            } control: {
                Toggle("Offer to move an event that's outside my working hours",
                       isOn: Binding(get: { shown.offerMoves }, set: { on in edit { $0.offerMoves = on } }))
                    .toggleStyle(NotchSwitch())
            }
            if hoursSaving {
                NotchSettingsChrome.note("Saving your hours…")
            } else if let draft = hoursEdit, !draft.canSave {
                NotchSettingsChrome.note(Self.saveLine(draft, saving: false), tone: .warn)
            }
            if let error = hoursError {
                HStack(spacing: 8) {
                    Text(error).font(.harbor(.footnote)).foregroundStyle(Theme.bad)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 8)
                    NotchSettingsChrome.pill("Retry", primary: true) { saveHours() }
                        .disabled(hoursSaving)
                    NotchSettingsChrome.pill("Revert") {
                        debounceTask?.cancel()
                        hoursEdit = nil
                        hoursError = nil
                    }
                    .disabled(hoursSaving)
                }
                .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 10)
            }
        } else {
            NotchSettingsRow("Working hours", help: "Your working and quiet hours, as Harbor's service holds them.") {
                Text(hoursChecking ? "Checking…" : "Not confirmed · check again")
            } control: {
                NotchSettingsChrome.pill("Check") { checkHours() }
                    .disabled(hoursChecking)
            }
        }
    }

    /// A start and an end, each a stepper in half hours. Neither may land on the
    /// other: equal working hours can't be saved, and equal quiet hours mean none.
    private func span(_ window: UserHours.Window, name: String, start: ClosedRange<Int>, end: ClosedRange<Int>,
                      set: @escaping (UserHours.Window) -> Void) -> some View {
        let startStepper = clockStepper(window.start, label: "\(name) start", range: start, avoiding: window.end) {
            set(UserHours.Window(start: $0, end: window.end))
        }
        let endStepper = clockStepper(window.end, label: "\(name) end", range: end, avoiding: window.start) {
            set(UserHours.Window(start: window.start, end: $0))
        }
        return ViewThatFits(in: .horizontal) {
            HStack(spacing: 6) {
                startStepper
                Text("to").font(.harbor(.body)).foregroundStyle(Theme.textMuted).accessibilityHidden(true)
                endStepper
            }
            VStack(alignment: .leading, spacing: 6) {
                startStepper
                endStepper
            }
        }
    }

    private func clockStepper(_ minute: Int, label: String, range: ClosedRange<Int>, avoiding other: Int,
                              set: @escaping (Int) -> Void) -> some View {
        let down = Self.step(minute, by: -1, in: range, avoiding: other)
        let up = Self.step(minute, by: 1, in: range, avoiding: other)
        return NotchSettingsChrome.stepper(UserHours.clock(minute, h24: Self.h24), label: label,
                                           decrease: down.map { next -> () -> Void in { set(next) } },
                                           increase: up.map { next -> () -> Void in { set(next) } })
    }

    /// The next half hour up or down, skipping `other`; nil past the range. A
    /// saved time between half hours steps to the nearest one on that side.
    private static func step(_ minute: Int, by direction: Int, in range: ClosedRange<Int>, avoiding other: Int) -> Int? {
        var next = direction > 0 ? (minute / 30 + 1) * 30 : ((minute + 29) / 30 - 1) * 30
        if next % 1440 == other % 1440 { next += direction * 30 }
        return range.contains(next) ? next : nil
    }

    private func dayButtons(_ days: Set<Int>) -> some View {
        HStack(spacing: 4) {
            ForEach(UserHours.dayLetters, id: \.day) { entry in
                let on = days.contains(entry.day)
                Button {
                    edit { $0.workingDays.formSymmetricDifference([entry.day]) }
                } label: {
                    Text(entry.letter).font(.harbor(.footnote, weight: .semibold))
                        .foregroundStyle(on ? Color.black : Theme.textSecondary)
                        .frame(width: Theme.iconButtonSize * Theme.textScale, height: Theme.iconButtonSize * Theme.textScale)
                        .background(Circle().fill(on ? Color(white: 0.95) : Theme.chipFill))
                        .overlay(Circle().strokeBorder(on ? Color.clear : Theme.chipStroke, lineWidth: 1))
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(entry.name)
                .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
            }
        }
        .fixedSize()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Working days")
    }

    /// "Weekdays", "Every day", or the chosen days in short.
    private static func daysLine(_ days: Set<Int>) -> String {
        if days.isEmpty { return "No days chosen" }
        if days == [0, 1, 2, 3, 4] { return "Weekdays" }
        if days.count == 7 { return "Every day" }
        return UserHours.dayLetters.filter { days.contains($0.day) }.map { String($0.name.prefix(3)) }
            .joined(separator: ", ")
    }

    private static func saveLine(_ draft: UserHours, saving: Bool) -> String {
        if saving { return "Saving · waiting for confirmation…" }
        if draft.workingDays.isEmpty { return "Choose at least one working day." }
        if !draft.canSave { return "Working hours can't start and end at the same time." }
        return "Not saved yet. " + draft.summaryLine(h24: h24)
    }

    /// The Mac's clock, as Day reads it, for every time shown here.
    private static var h24: Bool { HarborClock.uses24Hour(.autoupdatingCurrent) }

    /// Applies a change and debounces auto-save (350 ms) so rapid stepper clicks coalesce.
    private func edit(_ change: (inout UserHours) -> Void) {
        guard var draft = hoursEdit ?? hours else { return }
        change(&draft)
        hoursError = nil
        debounceTask?.cancel()
        if let saved = hours, Self.sameHours(draft, saved) {
            hoursEdit = nil
            return
        }
        hoursEdit = draft
        guard draft.canSave else { return }
        debounceTask = Task {
            try? await Task.sleep(nanoseconds: 350_000_000)
            guard !Task.isCancelled else { return }
            saveHours()
        }
    }

    /// What Save sends: the Brief's times are saved on their own.
    private static func sameHours(_ a: UserHours, _ b: UserHours) -> Bool {
        a.working == b.working && a.workingDays == b.workingDays && a.quiet == b.quiet && a.offerMoves == b.offerMoves
    }

    private func saveHours() {
        guard refreshes, let draft = hoursEdit, draft.canSave else { return }
        debounceTask?.cancel()
        hoursSaving = true
        hoursError = nil
        saveGeneration += 1
        hoursGeneration += 1
        let generation = saveGeneration
        let myHoursGen = hoursGeneration
        Task {
            let reply = await HarborClient().saveUserHours(draft)
            if myHoursGen == hoursGeneration { hoursSaving = false }
            guard generation == saveGeneration else { return }
            if let saved = reply.hours {
                hours = saved
                confirmedThisOpen = true
                settings.rememberUserHours(saved)
                if let latest = hoursEdit, Self.sameHours(latest, draft) {
                    hoursEdit = nil
                }
            } else {
                hoursError = reply.error ?? "Couldn't save your hours. They're still here; try again."
            }
        }
    }

    private func checkHours() {
        guard refreshes, !hoursChecking else { return }
        hoursChecking = true
        Task {
            let read = await HarborClient().userHours()
            hoursChecking = false
            if let read {
                hours = read
                confirmedThisOpen = true
            }
        }
    }

    // MARK: Calendar

    /// Whether what Harbor plans goes on the calendar, and which calendar. Turning
    /// it on asks for full Calendar access if Harbor doesn't have it; turning it off
    /// removes the upcoming events Harbor added, and touches nothing else.
    @ViewBuilder private var calendarRows: some View {
        NotchSettingsRow("Add Harbor's plan to your calendar",
                         help: "Study time, deadlines and to-dos Harbor plans for you, on a calendar you choose.",
                         detailLines: nil) {
            Text(calendarOn
                 ? "Study time, deadlines and to-dos Harbor plans for you are added to the calendar below, "
                   + "and reach Google Calendar if that is one of your accounts. Turning this off removes "
                   + "the upcoming ones Harbor added. Events you made are never touched."
                 : "Off. Harbor's plan stays in Harbor.")
        } control: {
            Toggle("Add Harbor's plan to your calendar",
                   isOn: Binding(get: { calendarOn }, set: { turnCalendar($0) }))
                .toggleStyle(NotchSwitch())
                .disabled(calendarTurning)
        }
        if calendarTurning {
            NotchSettingsChrome.note("Waiting for Calendar access…")
        }
        if let message = calendarMessage {
            NotchSettingsChrome.note(message, tone: .warn)
        }
        if calendarOn && !calendarChoices.isEmpty {
            NotchSettingsChrome.hairline
            NotchSettingsRow(OnboardingCalendarSyncCard.pickerLabel,
                             help: "The calendar Harbor's plan goes on. Only calendars that can be added to are listed.") {
                Text(calendarChoices.first(where: { $0.id == calendarSelection })?.title ?? "None chosen")
            }
            calendarPicker
        }
    }

    /// Writable calendars, grouped by account, as chips in place of a popup menu.
    private var calendarPicker: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(DayCalendarChoices.groups(calendarChoices)) { group in
                VStack(alignment: .leading, spacing: 5) {
                    Text(group.account).font(.harbor(.footnote, weight: .medium)).foregroundStyle(Theme.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityAddTraits(.isHeader)
                    NotchBriefChipFlow(spacing: 5) {
                        ForEach(group.choices) { choice in
                            calendarChip(choice.title, chosen: choice.id == calendarSelection) { choseCalendar(choice.id) }
                        }
                    }
                }
                .accessibilityElement(children: .contain)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
        .disabled(calendarTurning)
    }

    /// The kit's choice chip, but one a long calendar name shortens instead of
    /// pushing past the card.
    private func calendarChip(_ title: String, chosen: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).lineLimit(1).truncationMode(.tail)
                .font(.harbor(.body, weight: chosen ? .semibold : .regular))
                .foregroundStyle(chosen ? Color.black : Theme.textSecondary)
                .padding(.horizontal, 12).padding(.vertical, 5)
                .frame(minHeight: Theme.iconButtonSize)
                .background(Capsule().fill(chosen ? Color(white: 0.95) : Theme.chipFill))
                .overlay(Capsule().strokeBorder(chosen ? Color.clear : Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(title)
        .accessibilityLabel(title)
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }

    private func loadCalendars() async {
        calendarOn = DayCalendarSyncSettings.isEnabled()
        let edits = calendarEdits
        let choices = await Self.readCalendarChoices()
        // A switch flipped or a calendar picked during the read wins: the read is
        // older than it. Turning on reads the list again itself.
        guard edits == calendarEdits, !calendarTurning else { return }
        calendarOn = DayCalendarSyncSettings.isEnabled()
        calendarChoices = choices
        calendarSelection = DayCalendarChoices.selection(calendarChoices, stored: DayCalendarSyncSettings.calendarID()) ?? ""
        Self.keptCalendars = (calendarChoices, calendarSelection)
        if calendarOn, let problem = DayCalendarWriter.shared.problem { calendarMessage = problem }
    }

    /// The calendars, read off the main thread: opening a Calendar store takes a
    /// moment, and on the main thread it held up the section switch into Brief.
    private static func readCalendarChoices() async -> [DayCalendarChoice] {
        await Task.detached(priority: .userInitiated) { DayCalendarWriter.choices() }.value
    }

    private func choseCalendar(_ id: String) {
        guard refreshes else { return }
        calendarEdits += 1
        calendarSelection = id
        DayCalendarSyncSettings.set(enabled: true, calendarID: id)
    }

    private func turnCalendar(_ on: Bool) {
        guard refreshes, !calendarTurning else { return }
        calendarEdits += 1
        guard on else {
            calendarOn = false
            calendarMessage = nil
            DayCalendarSyncSettings.set(enabled: false, calendarID: nil)
            return
        }
        calendarTurning = true
        calendarMessage = nil
        Task { @MainActor in
            let access = await DayCalendarWriter.ensureFullAccess()
            calendarChoices = await Self.readCalendarChoices()
            let decision = OnboardingCalendarSyncCard.yes(hasFullAccess: access, choices: calendarChoices,
                                                          selected: DayCalendarSyncSettings.calendarID())
            calendarMessage = OnboardingCalendarSyncCard.message(for: decision)
            calendarTurning = false
            guard case .enable(let id) = decision else {
                calendarOn = false
                if !access { Permissions.openSettingsPane(FirstRunSetupView.settingsPane(.calendar)) }
                return
            }
            calendarSelection = id
            calendarOn = true
            DayCalendarSyncSettings.set(enabled: true, calendarID: id)
        }
    }
}

/// Chips that wrap onto a new line, from the leading edge, when a row runs out
/// of room. A chip wider than the row is offered the row's width.
private struct NotchBriefChipFlow: Layout {
    var spacing: CGFloat = 5

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        arrange(proposal.width ?? 300, subviews).size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let result = arrange(bounds.width, subviews)
        for (index, frame) in result.frames.enumerated() {
            subviews[index].place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                                  proposal: ProposedViewSize(frame.size))
        }
    }

    private func arrange(_ width: CGFloat, _ subviews: Subviews) -> (size: CGSize, frames: [CGRect]) {
        var frames: [CGRect] = []
        var x: CGFloat = 0
        var y: CGFloat = 0
        var lineHeight: CGFloat = 0
        var widest: CGFloat = 0
        for subview in subviews {
            let ideal = subview.sizeThatFits(.unspecified)
            let size = CGSize(width: min(ideal.width, width), height: ideal.height)
            if x > 0, x + size.width > width {
                y += lineHeight + spacing
                x = 0
                lineHeight = 0
            }
            frames.append(CGRect(x: x, y: y, width: size.width, height: size.height))
            widest = max(widest, x + size.width)
            x += size.width + spacing
            lineHeight = max(lineHeight, size.height)
        }
        return (CGSize(width: widest, height: frames.isEmpty ? 0 : y + lineHeight), frames)
    }
}

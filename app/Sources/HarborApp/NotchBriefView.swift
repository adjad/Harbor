import SwiftUI
import AppKit
import Contacts

private extension Theme {
    static let tileOpenFill = Color.white.opacity(0.14)
    static let tileOpenStroke = Color.white.opacity(0.32)
    static let tileFocusStroke = Color.white.opacity(0.6)
}

/// The notch's Brief tab: everything to know about the day. When the proactive
/// engine has run (`workspace.proactive`): the rest of today and the to-dos,
/// "Before you ask" cards, then mail and texts (ProactiveCards.swift), in one
/// column or, by the person's choice (`wideKey`), two in a wider panel.
/// Without it, one sentence about the day, then four count tiles (Today, Mail,
/// Messages, Events) over one list: the Top 3 by default, or the open tile's
/// list in its place, so opening a tile never pushes the tab past one list's
/// height. What Harbor is keeping in mind sits right under the sentence (on the
/// first launch day, under what Harbor does and when). Doing things belongs to
/// Ask and Day.
///
/// Everything comes from the day's plan, the composed brief the service already
/// sent, and the week's upcoming items (`NotchDay.swift`, `BriefSummary.swift`),
/// never a model call. Refresh composes the scheduled brief now, which "Ask
/// about this" continues from.
struct NotchBriefView: View {
    @NotchPageObserved var model: OverlayModel
    @NotchPageObserved var today: TodayModel
    /// The open tile; one at a time. None shows the Top 3.
    @State var open: BriefTile? = nil
    @FocusState private var focused: BriefTile?
    /// The focus ring shows only once the keyboard is in use, so the tile that
    /// takes focus when the tab opens doesn't look selected.
    @State private var keyboardNav = false
    /// "Keeping in mind" shows four lines until the person asks for all.
    @State private var showAllInMind = false
    /// The tiles whose list is opened past its first few lines ("+N more · Show all").
    @State private var showAllIn: Set<BriefTile> = []
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    /// The QA driver's full render: the proactive section without its scroll cap.
    private let uncapped: Bool
    /// Card, to-do and thread state; the app's shared one, or a QA scene's own.
    private let actions: ProactiveActions
    /// Two columns in the wider panel (OverlayView sets it from `wideKey`
    /// while the display has room).
    private let wide: Bool
    /// "Found in your mail": the app's one model, or a QA scene's own.
    private let mailMemory: MailMemoryModel
    /// Clear and Mark done on the Top 3's Needs you rows.
    @NotchPageObserved private var needActions: NeedsYouActionsModel = NotchBriefView.needsYouActions
    static let needsYouActions = NeedsYouActionsModel(baseURL: HarborClient.baseURL)
    /// Event-driven pre-meeting micro-moment (0–5 min before start).
    @NotchPageObserved private var meetingMoment: MeetingMicroMomentModel = MeetingMicroMomentModel.shared
    /// The person's choice: the Brief in two columns (true) or one.
    static let wideKey = "HarborBriefWide"

    /// Whether the page draws the proactive Brief: decided from the plan the
    /// page draws (`shownPlan`: the held one while today's read is on its way),
    /// not only the current plan. Opening the Brief while Day showed another
    /// day draws the held two-column Brief at once; asked from `currentPlan`
    /// alone, the panel stayed narrow until the read landed, then widened.
    /// NotchWide.canShow (the one place the width is decided, for the window and
    /// the content alike) asks this, so both agree on the first frame.
    @MainActor static func drawsEngineBrief(_ today: TodayModel) -> Bool {
        guard let plan = shownPlan(today) else { return false }
        return (today.isShowingCurrentDay || today.currentPlan == nil) && plan.workspace?.proactive != nil
    }

    @MainActor
    init(model: OverlayModel, today: TodayModel, open: String? = nil, uncapped: Bool = false,
         actions: ProactiveActions? = nil, wide: Bool = false, mailMemory: MailMemoryModel? = nil) {
        self.model = model
        self.today = today
        self.uncapped = uncapped
        self.actions = actions ?? .shared
        self.wide = wide
        self.mailMemory = mailMemory ?? MailMemoryCards.model
        // The QA driver names the old rows; each maps to the tile that holds it.
        _open = State(initialValue: open.flatMap { tag in
            switch tag {
            case "TODAY": return .today
            case "MAIL": return .mail
            case "TEXTS": return .messages
            case "CAL", "SOON": return .events
            default: return BriefTile(rawValue: tag)
            }
        })
    }

    /// Today's plan, or the one held for today while a read of it is on its
    /// way (BriefHold): opening the Brief from another day in Day shows the
    /// Brief at once instead of "Loading your day…".
    private var plan: TodayPlan? {
        if let current = today.currentPlan, today.isShowingCurrentDay { Self.held = (Self.holdKey(today), current) }
        return Self.shownPlan(today)
    }
    @MainActor private static var held: (key: String, plan: TodayPlan)?

    /// The plan the page draws, read without holding anything (the page's
    /// `plan` holds), so the window's width can ask it too.
    @MainActor private static func shownPlan(_ today: TodayModel) -> TodayPlan? {
        BriefHold.pick(current: today.currentPlan, held: held, key: holdKey(today), failed: !today.error.isEmpty)
    }

    @MainActor private static func holdKey(_ today: TodayModel) -> String {
        BriefHold.key(day: dayKey(today.now, today.timezone), zone: today.timezone.identifier)
    }

    private static func dayKey(_ date: Date, _ zone: TimeZone) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let c = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year ?? 0, c.month ?? 0, c.day ?? 0)
    }

    var body: some View {
        // Refresh presentation at minute boundaries while visible, without a
        // request or another background refresh loop. The model supplies the
        // clock so fixture dates and the Brief's timezone stay consistent.
        TimelineView(.periodic(from: BriefTimeContext(date: today.now, timezone: today.timezone).minuteStart, by: 60)) { _ in
            content
        }
        .environment(\.timeZone, today.timezone)
        .modifier(DayRefreshLoop(model: model, today: today))
        // While today has no summary: when it comes, and whether the first
        // one is being built (read again every 20 seconds while it is, so the
        // row goes if its retries run out; else every two minutes).
        // Brief opened: a stale mail cache is read now (MailReader; with Google off it may open Mail
        // hidden, MailRecache), so Brief isn't left with no mail just because Gmail is off.
        .onNotchPageShown {
            NotificationCenter.default.post(name: MailReader.briefOpened, object: nil)
            #if !HARBOR_NOTCH_QA
            Task { await meetingMoment.refresh() }
            #endif
        }
        // The Brief is always today, whatever day Day is showing (Day gets its day back).
        .onNotchPageShown { pinToToday() }
        .onNotchPageChange(of: today.followsToday) { pinToToday() }
        .notchPageTask(id: today.isShowingCurrentDay && composedBrief == nil) {
            guard today.isShowingCurrentDay, composedBrief == nil else { return }
            while !Task.isCancelled {
                await today.refreshBriefSchedule()
                try? await Task.sleep(for: .seconds(today.briefSchedule?.buildingFirst == true ? 20 : 300))
            }
        }
        .onReceive(NSWorkspace.shared.notificationCenter.publisher(for: NSWorkspace.didWakeNotification)) { _ in
            guard today.isShowingCurrentDay, composedBrief == nil else { return }
            Task { await today.refreshBriefSchedule() }
        }
        .onChange(of: buildingFirstBrief) { _, _ in model.onResize() }
        // Later's hours, read before the first Later needs them.
        // Not in a QA render, which never reaches the service.
        .task {
            #if !HARBOR_NOTCH_QA
            await needActions.loadHoursIfNeeded()
            #endif
        }
        // The full Brief replaces the building one with a short fade, not a jump.
        .animation(reduceMotion ? nil : .easeInOut(duration: 0.35), value: plan?.workspace?.proactive?.building ?? false)
        .onChange(of: plan?.workspace?.proactive?.building ?? false) { _, _ in model.onResize() }
    }

    /// The first launch day's first summary is on its way and none is on screen.
    private var buildingFirstBrief: Bool {
        today.isShowingCurrentDay && composedBrief == nil && today.briefSchedule?.buildingFirst == true
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: 12) {
            heading
            if let moment = meetingMoment.current {
                MeetingMicroMomentBanner(
                    moment: moment,
                    onStartMeet: {
                        model.tab = .meet
                        Task { await meetingMoment.dismissCurrent() }
                    },
                    onDismiss: { Task { await meetingMoment.dismissCurrent() } }
                )
            }
            if let notice = model.transientNotice { NotchChrome.notice(notice) }
            if !today.error.isEmpty { NotchChrome.notice(today.error) }
            if model.briefComposing {
                if let progress = model.dailySyncProgress {
                    SourceSyncTip(label: model.dailySyncLabel, progress: progress, sources: model.sourceSyncStatuses)
                }
                ProcessingRow(label: "Building your brief…")
            } else if buildingFirstBrief {
                ProcessingRow(label: "Building your first Brief…")
            }
            if let plan {
                // A held plan (BriefHold) is always today's.
                if today.isShowingCurrentDay || today.currentPlan == nil, let proactive = plan.workspace?.proactive {
                    // The proactive engine's Brief, with no opening sentence: what
                    // needs you (cards, mail and texts) and what is on your plate
                    // (calendar, school work, to-dos, found in mail), side by side
                    // when wide enough. It replaces the tiles and the Top 3.
                    // One "Finish setup" row until onboarding is done, then none.
                    BriefAccessRowsView(planMissing: Self.setupMissing(proactive.unreadSources(Self.coverage(plan))))
                    // Back after a long absence: the cards below are from
                    // before, and the refreshed ones replace them on their own.
                    // Back after a night or a day away: the sources are still coming in, so
                    // what shows is partial and says so; then the full Brief swaps in. Past
                    // the wait's timeout, what is shown and what didn't come in.
                    if proactive.building {
                        ProcessingRow(label: BriefBuilding.label)
                            .help(BriefBuilding.waitingLine(proactive.buildingFor) ?? BriefBuilding.label)
                            .transition(.opacity)
                    } else if let late = BriefBuilding.lateLine(proactive.late) {
                        Text(late).font(.harbor(size: 12)).foregroundStyle(Theme.textMuted)
                            .fixedSize(horizontal: false, vertical: true)
                            .transition(.opacity)
                    } else if proactive.updating && !proactive.isWorking { ProcessingRow(label: Self.updatingLabel) }
                    ProactiveBriefSection(proactive: proactive, model: model, today: today,
                                          minute: BriefTimeContext(date: today.now, timezone: today.timezone).minuteStart,
                                          planLoaded: today.lastRefreshed, zoneID: today.timezone.identifier,
                                          localeID: today.clockLocale.identifier,
                                          conversationSettled: model.conversationSettled, actions: actions,
                                          events: restOfToday(plan),
                                          allDayEvents: allDayToday(plan), endedEvents: endedToday(plan),
                                          scrollCap: uncapped ? nil : Self.proactiveCap,
                                          coverage: Self.coverage(plan), wide: wide,
                                          schoolRows: plan.study?.briefPlate ?? StudyUpcomingRows(),
                                          studyCards: plan.study?.briefCards ?? StudyBriefCards(),
                                          dueSoon: plan.study?.dueSoon ?? [],
                                          mailMemory: mailMemory)
                    .equatable()
                    // The Ready tab's footer is only what Harbor read; each card keeps
                    // its own Ask about this. The Emails tab leaves the footer out, so
                    // the board has the room.
                    BriefFootGate(actions: actions) {
                        HStack(spacing: 0) {
                            Spacer(minLength: 0)
                            workLine(proactive)
                        }
                    }
                } else {
                    let brief = BriefContent(plan: plan, today: today, composed: composedToday)
                    lede(brief.lede)
                    underLede(brief, plan)
                    legacy(plan, brief)
                }
            } else if today.error.isEmpty {
                // Nothing loaded yet, or the service is starting or busy: the
                // read retries itself, so this is a wait, never an error.
                ProcessingRow(label: Self.loadingLabel(today: today, starting: model.serviceStarting))
            } else {
                NotchChrome.chip("Try again", icon: "arrow.clockwise", help: "Reload your day") {
                    Task { await today.refresh() }
                }
                .disabled(today.busy)
            }
        }
    }

    private func pinToToday() {
        if BriefFollowsToday.pin(today) { Task { await today.refresh() } }
    }

    static let updatingLabel = "Updating your Brief…"

    /// The loading row's words: Harbor starting up on a cold launch, then a
    /// patient note if it takes a while; never a raw connection error.
    @MainActor static func loadingLabel(today: TodayModel, starting: Bool) -> String {
        today.outageNotice ?? (starting ? "Starting Harbor…" : "Loading your day…")
    }

    /// Every source's readability for the proactive Brief: Calendar and
    /// Reminders from the plan's own health, the rest from source_coverage.
    static func coverage(_ plan: TodayPlan) -> [SourceAccess] {
        ["calendar", "reminders", "email", "messages"].compactMap { plan.access($0) }
    }

    /// What the Finish setup row counts from the plan: the unread sources a permission fixes,
    /// and Contacts when macOS turned it down. Empty once onboarding is done.
    static func setupMissing(_ unread: [SourceAccess]) -> Set<BriefAccessRows.Source> {
        guard !BriefAccessRows.onboardingDone() else { return [] }
        return BriefAccessRows.missing(unread + [BriefFix.contactsAccess()].compactMap { $0 })
    }

    /// The tallest an opened row (to-dos, mail and texts) gets before it scrolls.
    static let proactiveCap: CGFloat = 300

    /// What Harbor read to make the Brief, short ("Harbor read 49 · skipped 3 ·
    /// found 3"); the whole work line is its tooltip.
    @ViewBuilder private func workLine(_ proactive: ProactiveState) -> some View {
        if let foot = proactive.footLine {
            Text(foot).font(.harbor(size: 11.5)).foregroundStyle(Theme.textMuted).lineLimit(1)
                .help(proactive.workLine ?? foot)
        }
    }

    private func lede(_ text: String) -> some View {
        Text(text)
            .font(.harbor(size: 16.5)).foregroundStyle(Theme.textPrimary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .textSelection(.enabled)
    }

    /// Calendar events still to come or under way today, soonest first.
    private func restOfToday(_ plan: TodayPlan) -> [BriefEvents.Row] {
        let now = today.now.timeIntervalSince1970
        return plan.displayBlocks
            .filter { ($0.kind == "calendar" || $0.kind == "manual") && !DayTimeline.isPlaceholderEvent($0.title)
                && ($0.end ?? $0.start + 1800) > now }
            .sorted { $0.start < $1.start }
            .map { (start: $0.start, end: $0.end, title: DayTimeline.eventTitle($0.title)) }
    }

    /// Today's all-day events by title, for the calendar line.
    private func allDayToday(_ plan: TodayPlan) -> [String] {
        plan.all_day.filter { !DayTimeline.isPlaceholderEvent($0.title) }.map { DayTimeline.eventTitle($0.title) }
    }

    /// How many of today's timed events have already ended: with none left,
    /// the calendar line says nothing is left rather than nothing was on.
    private func endedToday(_ plan: TodayPlan) -> Int {
        let now = today.now.timeIntervalSince1970
        return plan.displayBlocks.filter { ($0.kind == "calendar" || $0.kind == "manual") && !DayTimeline.isPlaceholderEvent($0.title)
            && ($0.end ?? $0.start + 1800) <= now }.count
    }

    /// Ask about this, and the way to the Day tab.
    private func footerChips(_ plan: TodayPlan) -> some View {
        HStack(spacing: 8) {
            askChip(plan)
            Spacer()
            NotchChrome.chip("See my day →", icon: nil, help: "The rest of today, hour by hour (⌘3)") {
                model.tab = .day
            }
        }
    }

    private func askChip(_ plan: TodayPlan) -> some View {
        NotchChrome.chip("Ask about this", icon: "bubble.left", help: "Continue from this in Ask") {
            // Continue the brief's saved chat only when that brief is the
            // one on screen; otherwise ask about what is shown.
            if let brief = model.brief, !brief.sessionId.isEmpty,
               StoredBrief.shownIsLive(shown: composedBrief, live: (text: brief.text, at: brief.receivedAt)) {
                model.askAboutBrief()
            } else {
                model.askAbout(BriefContent(plan: plan, today: today, composed: composedToday).lede, reference: "")
            }
        }
        .disabled(!model.conversationSettled)
    }

    /// The Brief without the proactive engine: four tiles over the Top 3.
    @ViewBuilder private func legacy(_ plan: TodayPlan, _ brief: BriefContent) -> some View {
        tileStrip(brief)
        // The Top 3 and a tile's list take the same place, cross-fading;
        // the area clips so neither draws past it while the panel resizes.
        ZStack(alignment: .topLeading) {
            if let tile = open, let shown = brief.tiles[tile] {
                tileList(tile, shown.detail).id(tile.rawValue)
                    .transition(reduceMotion ? .identity : .opacity)
            } else {
                topList(brief.top, glance: brief.glance, school: brief.school, studyCards: brief.studyCards,
                        unread: brief.unread, uncheckedMail: brief.uncheckedMail).id("top")
                    .transition(reduceMotion ? .identity : .opacity)
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .clipped()
        if !brief.suggestions.isEmpty { suggestionsRow(brief.suggestions) }
        MailMemorySection(memory: mailMemory, onResize: { model.onResize() })
        footerChips(plan)
    }

    /// Right under the sentence, in both layouts: the one Finish setup row (until
    /// onboarding is done), what Harbor does and when (first launch day), and what it is keeping
    /// in mind (the day's goal among it).
    @ViewBuilder private func underLede(_ brief: BriefContent, _ plan: TodayPlan) -> some View {
        BriefAccessRowsView(planMissing: Self.setupMissing(Self.coverage(plan).filter { plan.unreadSources.contains($0.source) }))
        if !brief.intro.isEmpty { introLines(brief.intro) }
        if !brief.summary.isEmpty { goalLines(brief.summary) }
    }

    // MARK: - Tiles

    private func tileStrip(_ brief: BriefContent) -> some View {
        HStack(spacing: 8) {
            ForEach(BriefTile.allCases) { tile in
                tileButton(tile, count: brief.tiles[tile]?.count)
            }
        }
        // Arrow keys move between tiles; Tab and Shift-Tab do too, natively.
        .onKeyPress(.leftArrow) { moveFocus(-1) }
        .onKeyPress(.rightArrow) { moveFocus(1) }
        .onKeyPress(.upArrow) { moveFocus(-1) }
        .onKeyPress(.downArrow) { moveFocus(1) }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Today at a glance")
    }

    private func moveFocus(_ offset: Int) -> KeyPress.Result {
        keyboardNav = true
        focused = (focused ?? open ?? .today).moved(offset)
        return .handled
    }

    private func tileButton(_ tile: BriefTile, count: Int?) -> some View {
        let isOpen = open == tile
        let isFocused = focused == tile && keyboardNav
        let quiet = (count ?? 0) == 0
        let hint: String = isOpen ? "Back to the Top 3 (\(tile.shortcut))" : "Show \(tile.title) (\(tile.shortcut))"
        return Button { keyboardNav = false; toggle(tile) } label: {
            VStack(alignment: .leading, spacing: 3) {
                Text(tile.title.uppercased())
                    .font(.harbor(size: 10, design: .monospaced))
                    .foregroundStyle(isOpen ? Theme.textSecondary : Theme.textMuted)
                Text(count.map(String.init) ?? "–")
                    .font(.harbor(size: 20, weight: .semibold)).monospacedDigit()
                    .foregroundStyle(quiet && !isOpen ? Theme.textSecondary : Theme.textPrimary)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10).padding(.vertical, 7)
            .background(RoundedRectangle(cornerRadius: 8).fill(isOpen ? Theme.tileOpenFill : Theme.chipFill))
            .overlay(RoundedRectangle(cornerRadius: 8)
                .stroke(isFocused ? Theme.tileFocusStroke : isOpen ? Theme.tileOpenStroke : Theme.chipStroke,
                        lineWidth: isFocused ? 1.5 : 1))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .focusable()
        .focusEffectDisabled()
        .focused($focused, equals: tile)
        .onKeyPress(.space) { keyboardNav = true; toggle(tile); return .handled }
        .onKeyPress(.return) { keyboardNav = true; toggle(tile); return .handled }
        .onKeyPress(.tab) { keyboardNav = true; return .ignored }
        .keyboardShortcut(KeyEquivalent(tile.shortcut), modifiers: [])
        .help(hint)
        .accessibilityLabel(count.map { "\(tile.title), \($0)" } ?? "\(tile.title), not read yet")
        .accessibilityValue(isOpen ? "Expanded" : "Collapsed")
        .accessibilityHint(isOpen ? "Shows the Top 3 again" : "Shows the \(tile.title) list in place of the Top 3")
    }

    /// Opening a tile swaps the list under the strip. A taller list grows the
    /// panel before it fades in, so it never renders clipped; a shorter one
    /// leaves the window as it is until the old list has gone
    /// (OverlayPanel.resizeToFit holds a shrink for the animation).
    private func toggle(_ tile: BriefTile) {
        let next = open == tile ? nil : tile
        if reduceMotion {
            open = next
            model.onResizeNow()
            model.onResize()
            return
        }
        withAnimation(Theme.Motion.panel) { open = next }
        // Measure in this run-loop turn, before the first animated frame, and
        // again once SwiftUI has laid the change out.
        model.onResizeNow()
        model.onResize()
    }


    // MARK: - Rows

    /// The default view: the Top 3, then what mail and texts are about.
    private func topList(_ all: [BriefDetail.Line], glance: [BriefDetail.Line], school: StudyUpcomingRows = StudyUpcomingRows(),
                         studyCards: StudyBriefCards = StudyBriefCards(),
                         unread: [String] = [], uncheckedMail: UncheckedMail = UncheckedMail()) -> some View {
        // A row the service just confirmed cleared or done leaves at once; the
        // refreshed plan then fills its place. A row put off with Later stays out
        // until its morning, read again on each minute's redraw, and the next
        // candidate takes its place (`all` holds every candidate, not three).
        let lines = NeedsYouSnooze.shown(all) { needActions.isHidden($0) }
        let width = Self.labelWidth(lines + glance)
        return VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 6) {
                Text("TOP 3").font(.harbor(size: 10, design: .monospaced)).foregroundStyle(Theme.textMuted)
                    .accessibilityAddTraits(.isHeader)
                if lines.isEmpty {
                    row(BriefDetail.Line(id: "empty", leading: "", text: BriefTiles.emptyTop(unread: unread, uncheckedMail: uncheckedMail), muted: true), width: width)
                } else {
                    ForEach(lines) { row($0, width: width) }
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Top 3")
            if !glance.isEmpty {
                // A hairline keeps a Top 3 mail item from reading as the summary's first line.
                Rectangle().fill(Theme.hairline).frame(height: 1).accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 6) {
                    ForEach(glance) { line in
                        if line.id == "glance-SCHOOL" {
                            schoolGlance(line, rows: school, width: width)
                            // What Study got ready, under the School line.
                            if !studyCards.isEmpty {
                                StudyBriefCardsView(cards: studyCards, model: model, leading: width + Self.labelGap,
                                                    showsMore: school.moreLine == nil)
                                    .textSelection(.disabled)
                            }
                        }
                        else { row(line, width: width) }
                    }
                }
                .accessibilityElement(children: .contain)
                .accessibilityLabel("Mail and texts")
            }
            // With no School line (nothing due this week), the study cards stand on their own.
            if !studyCards.isEmpty && !glance.contains(where: { $0.id == "glance-SCHOOL" }) {
                StudyBriefCardsView(cards: studyCards, model: model, leading: width + Self.labelGap)
                    .textSelection(.disabled)
            }
        }
        .textSelection(.enabled)
    }

    /// The School line, which opens Study: the summary with Study ›, then
    /// this week's work one line each and "+N more in Study".
    private func schoolGlance(_ line: BriefDetail.Line, rows: StudyUpcomingRows, width: CGFloat) -> some View {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = today.timezone
        return Button { model.tab = .study } label: {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: Self.labelGap) {
                    Text(line.leading.uppercased())
                        .font(.harbor(size: 10, design: .monospaced)).foregroundStyle(Theme.textMuted)
                        .frame(width: width, alignment: .leading)
                    Text(line.text).font(.harbor(size: 13.5)).foregroundStyle(line.muted ? Theme.textMuted : Theme.textPrimary)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    HStack(spacing: 2) {
                        Text("Study")
                        Image(systemName: "chevron.right").font(.harbor(size: 8, weight: .bold))
                    }
                    .font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary).fixedSize()
                }
                ForEach(Array(rows.items.enumerated()), id: \.offset) { _, item in
                    let assignment = item.assignment
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(assignment.title).font(.harbor(size: 12.5)).foregroundStyle(Theme.textSecondary)
                            .lineLimit(1).layoutPriority(1)
                        Text(item.course).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted).lineLimit(1)
                        Spacer(minLength: 8)
                        Text(StudyText.dueShort(assignment, now: today.now, calendar: calendar, locale: today.clockLocale))
                            .font(.harbor(size: 11.5)).monospacedDigit().foregroundStyle(Theme.textMuted)
                            .lineLimit(1).fixedSize()
                    }
                    .padding(.leading, width + Self.labelGap)
                    // The title and course may be cut short; the whole of both on hover.
                    .help([assignment.title, item.course].filter { !$0.isEmpty }.joined(separator: " · "))
                }
                if let more = rows.moreLine {
                    Text(more).font(.harbor(size: 11)).foregroundStyle(Theme.textMuted)
                        .padding(.leading, width + Self.labelGap)
                }
            }
            .frame(minHeight: 24)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .textSelection(.disabled)
        .help("Your school work" + NotchTab.study.shortcutHint())
        .accessibilityLabel("School: " + line.text
            + (rows.isEmpty ? "" : ". " + StudyText.upcomingSpoken(rows, now: today.now, calendar: calendar)))
        .accessibilityHint("Opens Study")
    }

    private func tileList(_ tile: BriefTile, _ detail: BriefDetail) -> some View {
        let showAll = showAllIn.contains(tile)
        // Every line is kept; the ones past the first few sit under "+N more · Show all".
        let lines = detail.visible(showAll: showAll)
        let width = Self.labelWidth(lines)
        return VStack(alignment: .leading, spacing: 6) {
            Text(tile.title.uppercased()).font(.harbor(size: 10, design: .monospaced)).foregroundStyle(Theme.textMuted)
                .accessibilityAddTraits(.isHeader)
            ForEach(lines) { line in
                if line.toggle {
                    BriefShowAllButton(hidden: detail.foldedCount, expanded: showAll) {
                        if showAll { showAllIn.remove(tile) } else { showAllIn.insert(tile) }
                        model.onResize()
                    }
                    .padding(.leading, width + Self.labelGap)
                } else {
                    row(line, width: width)
                }
            }
            Button {
                if let action = detail.action { BriefFix.open(action) }
                else { NotchChrome.open(detail.source) }
            } label: {
                Text(detail.action.map(Permissions.fixLabel) ?? "Open \(NotchChrome.appName(detail.source)) ↗").font(.harbor(size: 12.5, weight: .medium))
                    .foregroundStyle(Theme.textPrimary).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .padding(.leading, width + Self.labelGap)
            .padding(.top, 2)
        }
        .textSelection(.enabled)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(tile.title)
    }

    /// What Harbor is keeping in mind (the day's goal among it): four lines,
    /// then "Show all" for the rest.
    private func goalLines(_ lines: [String]) -> some View {
        let (shown, more) = ComposedBrief.inMind(lines, showAll: showAllInMind)
        let rows = shown.enumerated().map { BriefDetail.Line(id: "goal-\($0.offset)", leading: $0.offset == 0 ? "In mind" : "", text: $0.element) }
        let width = Self.labelWidth(rows)
        return VStack(alignment: .leading, spacing: 4) {
            ForEach(rows) { row($0, width: width, secondary: true) }
            if more > 0 || showAllInMind && lines.count > ComposedBrief.keepingShown {
                Button(showAllInMind ? "Show fewer" : "Show all \(lines.count)") {
                    showAllInMind.toggle()
                    model.onResize()
                }
                .buttonStyle(.plain).font(.harbor(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                .padding(.leading, width + Self.labelGap)
                .accessibilityHint(showAllInMind ? "Shows the first four" : "Shows \(more) more")
            }
        }
        .textSelection(.enabled)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Keeping in mind")
    }

    /// The first launch day's line about what Harbor does on its own and when.
    private func introLines(_ lines: [String]) -> some View {
        let rows = lines.enumerated().map { BriefDetail.Line(id: "intro-\($0.offset)", leading: $0.offset == 0 ? "How it works" : "", text: $0.element) }
        return VStack(alignment: .leading, spacing: 4) {
            ForEach(rows) { row($0, width: Self.labelWidth(rows), secondary: true) }
        }
        .textSelection(.enabled)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("How Harbor works")
    }

    /// The tab's one row style: a mono label column, then the text. A row
    /// without a label keeps the column, so every list's text lines up. A Needs
    /// you row adds its trailing × (Clear, Mark done for a reminder, and Later).
    @ViewBuilder private func row(_ line: BriefDetail.Line, width: CGFloat, secondary: Bool = false) -> some View {
        if let need = line.need, !needActions.actions(for: need).isEmpty {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    plainRow(line, width: width, secondary: secondary)
                    needControls(need)
                }
                if let failure = needActions.failures[need.id] {
                    Text(failure).font(.harbor(size: 11.5)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.leading, width + Self.labelGap)
                }
            }
            .accessibilityElement(children: .contain)
        } else {
            plainRow(line, width: width, secondary: secondary)
        }
    }

    private func needControls(_ need: NeedsYouRow) -> some View {
        NeedsYouRowControls(row: need, actions: needActions, onResize: { model.onResize() },
                            onConfirmed: { await today.refresh(afterMutation: true) })
    }

    private func plainRow(_ line: BriefDetail.Line, width: CGFloat, secondary: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: Self.labelGap) {
            // An empty label still sets a baseline; an empty Text doesn't, and
            // throws the row's first-baseline alignment off.
            Text(line.leading.isEmpty ? " " : line.leading.uppercased())
                .font(.harbor(size: 10, design: .monospaced)).foregroundStyle(Theme.textMuted)
                .frame(width: width, alignment: .leading)
            Text(line.text).font(.harbor(size: line.paragraph ? 14 : 13.5))
                .foregroundStyle(line.muted ? Theme.textMuted : secondary ? Theme.textSecondary : Theme.textPrimary)
                .lineLimit(line.paragraph ? nil : 2).fixedSize(horizontal: false, vertical: true)
                .padding(.bottom, line.paragraph ? 3 : 0)
            Spacer(minLength: 0)
        }
        .accessibilityElement(children: .combine)
    }

    static let labelGap: CGFloat = 10

    /// Room for "DUE 11:59 PM"; for "10:00 AM–11:30 AM" only when a row has a span.
    static func labelWidth(_ lines: [BriefDetail.Line]) -> CGFloat {
        lines.contains { $0.leading.contains("–") } ? 118 : 78
    }

    private func suggestionsRow(_ suggestions: [BriefTimeContext.Suggestion]) -> some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 8) { suggestionButtons(suggestions) }
            VStack(alignment: .leading, spacing: 6) { suggestionButtons(suggestions) }
        }
        .disabled(!model.conversationSettled)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Suggestions for this time of day")
    }

    @ViewBuilder private func suggestionButtons(_ suggestions: [BriefTimeContext.Suggestion]) -> some View {
        ForEach(suggestions) { suggestion in
            NotchChrome.chip(suggestion.title, icon: "arrow.up.right",
                             help: "Open Ask with a prompt you can review and send") {
                model.askAbout(suggestion.prompt)
            }
        }
    }

    /// Today's composed Daily Summary, when the Brief shows today: the newer of
    /// the one this launch received (the live event or Refresh) and the one the
    /// service kept, which survives a relaunch.
    private var composedBrief: (text: String, at: Date)? {
        guard today.isShowingCurrentDay else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = today.timezone
        let now = today.now
        return StoredBrief.newest(live: model.brief.map { (text: $0.text, at: $0.receivedAt) }, stored: today.storedBrief,
                                  sameDay: { calendar.isDate($0, inSameDayAs: now) })
    }

    private var composedToday: ComposedBrief? {
        composedBrief.map { ComposedBrief.parse($0.text) }
    }

    private var heading: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(today.selectedDate, format: .dateTime.weekday(.wide).month(.abbreviated).day())
                .font(.harbor(size: 18, weight: .semibold)).foregroundStyle(Theme.textPrimary)
            Spacer()
            if let updated = updatedAt {
                Text("Updated " + updated.formatted(date: .omitted, time: .shortened))
                    .font(.harbor(size: 12)).foregroundStyle(Theme.textMuted)
            }
            NotchChrome.iconButton(model.briefComposing ? "ellipsis" : "arrow.clockwise",
                                   help: "Compose a new brief and reload your day") {
                model.runDailySummary()
                Task { await today.refresh() }
            }
            .disabled(model.briefComposing || today.busy)
        }
    }

    /// The newer of the composed brief and the day's plan.
    private var updatedAt: Date? {
        let planned = plan.map { Date(timeIntervalSince1970: $0.generated_at) }
        guard let brief = composedBrief else { return planned }
        return max(brief.at, planned ?? brief.at)
    }
}

/// The Brief's sentence, tiles, Top 3 and closing lines for one plan.
@MainActor
struct BriefContent {
    let lede: String
    let suggestions: [BriefTimeContext.Suggestion]
    /// Service-selected, structured needs-you rows, on today only: the first
    /// candidates for the Top 3.
    let needsYou: NeedsYouList?
    /// What Harbor is keeping in mind, from today's composed Daily Summary
    /// (the day's goal among it); empty without one.
    let summary: [String]
    /// What Harbor does on its own and when, from the first launch day's summary.
    let intro: [String]
    /// Each tile's count and list, from the same lists.
    let tiles: [BriefTile: BriefTileContent]
    /// The candidates for the three things that matter most, in order, shown
    /// (three of them, less rows cleared or put off) while no tile is open.
    let top: [BriefDetail.Line]
    /// What mail and texts are about, under the Top 3.
    let glance: [BriefDetail.Line]
    /// This week's school work under the School line (today only).
    let school: StudyUpcomingRows
    /// What Study got ready and the topics to look at again (today only).
    let studyCards: StudyBriefCards
    /// Today's sources Harbor couldn't read ("calendar", "reminders", "email",
    /// "messages"): the lede and the Top 3 never give an all-clear for them.
    let unread: [String]
    /// Google accounts Harbor couldn't check, named wherever mail is unread.
    let uncheckedMail: UncheckedMail

    init(plan: TodayPlan, today: TodayModel, composed: ComposedBrief?) {
        let now = today.now.timeIntervalSince1970
        let bounds = today.dayInterval
        let dayStart = bounds.start.timeIntervalSince1970, dayEnd = bounds.end.timeIntervalSince1970
        let isToday = today.isShowingCurrentDay
        let zone = today.timezone
        let time = BriefTimeContext(date: today.now, timezone: zone)
        suggestions = time.suggestions(isToday: isToday)
        let needs = (plan.workspace?.attention ?? []).filter { $0.source != "calendar" }
        let reference = isToday ? now : dayStart
        // Calendar entries, whatever they're called ("1:1", an emoji, no title).
        let calendarBlocks = plan.displayBlocks.filter {
            ($0.kind == "calendar" || $0.kind == "manual") && !DayTimeline.isPlaceholderEvent($0.title)
        }
            .sorted { $0.start < $1.start }
        // Calendar entries only; learned away windows never make a day busy.
        let loadEvents = calendarBlocks.map { DayLoad.Event(title: DayTimeline.eventTitle($0.title), start: $0.start, end: $0.end) }
        let load = DayLoad.assess(events: loadEvents,
                                  allDay: plan.all_day.map(\.title), from: reference, dayStart: dayStart,
                                  isToday: isToday, zone: zone, locale: today.clockLocale,
                                  workStart: plan.preferences.start_minute, workEnd: plan.preferences.end_minute)
        let dueToday = needs.filter { ($0.due_ts ?? .infinity) >= reference && ($0.due_ts ?? .infinity) <= dayEnd }
            .sorted { ($0.due_ts ?? 0) < ($1.due_ts ?? 0) }.map(\.title)
        let overdue = isToday ? needs.filter { ($0.due_ts ?? .infinity) < now }.map(\.title) : []
        let next = calendarBlocks.first { $0.start > reference }.map { (title: DayTimeline.eventTitle($0.title), time: today.clock($0.start)) }
        let weekday = today.selectedDate.formatted(Date.FormatStyle(timeZone: zone).weekday(.wide))
        let calendarKnown = plan.sources["calendar"]?.ready == true || !calendarBlocks.isEmpty
            || plan.all_day.contains { !DayTimeline.isPlaceholderEvent($0.title) }
        // What Harbor couldn't read, so nothing here reads as an all-clear for it.
        // A calendar whose events are on screen anyway isn't called unseen.
        let calendarAccess = calendarKnown ? nil : plan.access("calendar")
        let remindersAccess = plan.access("reminders")
        unread = isToday ? plan.unreadSources.filter { $0 != "calendar" || !calendarKnown } : []
        uncheckedMail = isToday ? plan.uncheckedMail : UncheckedMail()
        // The service's pick from the same attention items as the Day tab's Needs you.
        let needsList = isToday ? plan.workspace?.needs_you.flatMap { picked in
            DayTimeline.needsYouList(picked.items.map { NeedsYouInput(id: $0.id, kind: $0.kind, text: $0.text,
                                                                      due: $0.due_ts, allDay: $0.all_day ?? false,
                                                                      fingerprint: $0.fingerprint,
                                                                      canComplete: $0.can_complete ?? false,
                                                                      url: $0.url) },
                                     more: picked.more, clock: today.clock)
        } : nil
        needsYou = needsList
        lede = DayTimeline.lede(weekday: weekday, isToday: isToday, load: calendarKnown ? load.verdict : nil,
                                dueToday: dueToday, overdue: overdue, next: next, othersNeedYou: needsList != nil,
                                openingOverride: time.opening(weekday: weekday, isToday: isToday,
                                                              load: calendarKnown ? load.verdict : nil, events: loadEvents),
                                dueReference: time.duePhrase(isToday: isToday), unread: unread,
                                uncheckedMail: uncheckedMail)

        func coverage(_ source: String) -> DailySourceCoverage? {
            plan.workspace?.source_coverage.first { $0.source == source }
        }
        func need(_ item: DailyAttentionItem) -> BriefNeed {
            BriefNeed(title: item.title, sender: item.sender ?? "", person: item.person ?? false,
                      received: item.received_ts, replied: item.replied ?? false)
        }
        let mailNeeds = needs.filter { $0.source == "email" }.map(need)
        let textNeeds = needs.filter { $0.source == "messages" }.map(need)
        let upcoming = UpcomingItem.parseList(today.upcomingReply).map {
            UpcomingItem.soon($0, after: reference, dayEnd: dayEnd)
        }
        func when(_ item: UpcomingItem) -> String {
            item.allDay ? Date(timeIntervalSince1970: item.when).formatted(Date.FormatStyle(timeZone: zone).weekday(.abbreviated))
                : NotchChrome.dayClock(item.when, zone: zone, locale: today.clockLocale)
        }
        // "Nothing in the next week" only once calendar and reminders are read.
        let weekRead = calendarKnown && coverage("reminders")?.ready == true
        // Today's section of the composed summary; nil (the list says none
        // came yet) only once the kept summary has been checked, so a relaunch
        // doesn't flash the note before it loads.
        func summarySection(_ kind: ComposedBrief.Kind) -> [String]? {
            guard isToday else { return [] }
            if let composed { return composed.lines(kind) }
            return today.storedBriefChecked ? nil : []
        }
        // Said when none came yet: the real summary times once they're read.
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let noSummary = today.briefSchedule.map {
            $0.noSummaryLine(hour: calendar.component(.hour, from: today.now), locale: today.clockLocale)
        } ?? BriefDetail.noSummaryYet

        // Today: reminders and deadlines due by the end of the day (and what's
        // overdue), then the Day tab's tasks, each once.
        let reminders: [BriefTodo] = needs.filter { ["reminders", "harbor"].contains($0.source) && ($0.due_ts ?? .nan).isFinite }
            .map { BriefTodo(id: $0.id, title: $0.title, due: $0.due_ts, allDay: $0.all_day == true) }
        // School deadlines (source "study") have their own SCHOOL line, so
        // they are not to-dos as well.
        let deadlines: [BriefTodo] = plan.deadlines.filter { $0.source != "study" }.map { BriefTodo(id: $0.id, title: $0.title, due: $0.due_ts, allDay: $0.all_day == true) }
        let dated = reminders + deadlines
        let active = plan.tasks.filter { $0.status == "active" && $0.day == plan.day }
        let datedTasks = active.filter { ($0.due_ts ?? .nan).isFinite }
            .map { BriefTodo(id: $0.id, title: $0.title, due: $0.due_ts) }
        let undated = active.filter { !($0.due_ts ?? .nan).isFinite }
            .map { BriefTodo(id: $0.id, title: $0.title, start: $0.pinned_start) }
        let todos = BriefTiles.todo(dated: dated + datedTasks, tasks: undated, now: now, dayStart: dayStart,
                                    dayEnd: dayEnd, isToday: isToday)
        let todayDetail = BriefTiles.todayDetail(todos, now: now, dayStart: dayStart, clock: today.clock,
                                                 reminders: isToday ? remindersAccess : nil)

        // Mail and Messages: the counts their lists give, and the regular
        // summaries the rows' dropdowns always showed.
        // Mail as access("email") sees it: read through Google counts as read.
        let mailTile = plan.mailTile
        let mailReady = mailTile?.ready == true
        let textsBlocked = coverage("messages")?.blocked == "full_disk_access"
        let textsReady = coverage("messages")?.ready == true && !textsBlocked
        let mailDetail = BriefDetail.mail(needing: mailNeeds, ready: mailReady, summary: summarySection(.mail),
                                          prose: isToday ? plan.workspace?.mail_summary?.text : nil,
                                          access: mailTile?.access, noSummary: noSummary)
        let textsDetail = BriefDetail.texts(needing: textNeeds, ready: coverage("messages")?.ready == true,
                                            needsAccess: textsBlocked, summary: summarySection(.messages),
                                            access: coverage("messages")?.access, noSummary: noSummary,
                                            age: { BriefTexts.age($0, now: now) })

        // Events: today's calendar, then what's coming up this week.
        let events = calendarBlocks.map { (title: $0.title, start: $0.start, end: $0.end) }
        let allDay = plan.all_day.filter { !DayTimeline.isPlaceholderEvent($0.title) }.map { DayTimeline.eventTitle($0.title) }
        let todayEvents = allDay.isEmpty && events.isEmpty ? []
            : BriefDetail.calendar(allDay: allDay, events: events, unsynced: false, clock: today.clock).lines
        let eventsDetail = BriefTiles.eventsDetail(today: todayEvents, unsynced: !calendarKnown,
                                                   soon: upcoming.flatMap { $0.isEmpty && !weekRead ? nil : $0 }, when: when,
                                                   access: calendarAccess)

        tiles = [
            .today: BriefTileContent(count: todos.count, detail: todayDetail),
            .mail: BriefTileContent(count: mailReady ? BriefMail.shown(mailNeeds).count + BriefMail.privateCount(mailNeeds) : nil,
                                    detail: mailDetail),
            .messages: BriefTileContent(count: textsReady ? BriefTexts.waiting(textNeeds).count : nil, detail: textsDetail),
            .events: BriefTileContent(count: calendarKnown ? todayEvents.count : nil, detail: eventsDetail),
        ]
        let nextEvent = isToday ? calendarBlocks.first { $0.start > now }.map {
            BriefDetail.Line(id: "next-" + $0.id, leading: today.clock($0.start), text: $0.title)
        } : nil
        // Every candidate in order; topList takes three once hidden rows are out.
        top = BriefTiles.top(picked: needsList?.rows ?? [], todos: todayDetail.lines, next: nextEvent, limit: .max)
        let rows = DayTimeline.briefLines(calendar: nil,
                                          // Partly read mail shows its headline here, not "Nothing needs a reply".
                                          mail: mailTile.map { (ready: $0.ready && $0.access?.readable != false, needing: mailNeeds) },
                                          texts: coverage("messages").map { (ready: $0.ready, needing: textNeeds) },
                                          textsNeedAccess: textsBlocked,
                                          mailAccess: mailTile?.access, textsAccess: coverage("messages")?.access,
                                          mailOverview: plan.workspace?.mail_overview?.text,
                                          textsOverview: plan.workspace?.texts_overview?.text, soon: .unknown,
                                          school: isToday ? plan.study?.briefHeadline ?? "" : "")
        glance = BriefTiles.glance(rows, mailProse: isToday ? plan.workspace?.mail_summary?.text : nil)
        school = isToday ? plan.study?.briefUpcoming ?? StudyUpcomingRows() : StudyUpcomingRows()
        studyCards = isToday ? plan.study?.briefCards ?? StudyBriefCards() : StudyBriefCards()
        summary = composed?.keeping ?? []
        intro = composed?.intro ?? []
    }
}

/// Opens a Brief or Day fix link. A Google account to reconnect opens Harbor's
/// own settings on the Google section, through the notification AppDelegate
/// observes (.harborOpenSettings); everything else is a System Settings page
/// (Permissions.openFix, which asks in Harbor first when macOS never has).
enum BriefFix {
    @MainActor static func open(_ action: BriefDetail.Action) {
        if action == BriefDetail.googleSettings {
            NotificationCenter.default.post(name: .harborOpenSettings, object: nil)
            return
        }
        if let url = URL(string: action.url) { Permissions.openFix(url) }
    }

    /// Contacts as Brief and Day show it, while Contacts is on in Harbor's Settings
    /// (ContactsReader.enabledKey): a row once macOS said no, or while it never
    /// asked and Harbor reads your texts (so they show numbers). Reads the status
    /// only; its Allow… asks.
    static func contactsAccess() -> SourceAccess? {
        let status = contactsStatus()
        let enabled = UserDefaults.standard.object(forKey: ContactsReader.enabledKey) as? Bool ?? true
        return SourceAccess.contacts(denied: status == .denied || status == .restricted, enabled: enabled,
                                     textsWithoutNames: status == .notDetermined && contactsMemo.messagesReadable())
    }

    /// Contacts' status, asked of macOS at most every 5 seconds. Brief and Day
    /// build this row in every update, and the question goes to the privacy
    /// service each time, which held a tab switch's first frame back.
    private static func contactsStatus() -> CNAuthorizationStatus {
        contactsMemo.lock.lock(); defer { contactsMemo.lock.unlock() }
        let now = ProcessInfo.processInfo.systemUptime
        if let known = contactsMemo.status, now - contactsMemo.at < 5 { return known }
        let status = CNContactStore.authorizationStatus(for: .contacts)
        contactsMemo.status = status
        contactsMemo.at = now
        return status
    }
    private final class ContactsMemo: @unchecked Sendable {
        let lock = NSLock()
        var status: CNAuthorizationStatus?
        var at: TimeInterval = 0
        var readable: Bool?
        var readableAt: TimeInterval = 0

        /// Whether Harbor reads your texts (Full Disk Access), looked at most every 5 seconds.
        func messagesReadable() -> Bool {
            lock.lock(); defer { lock.unlock() }
            let now = ProcessInfo.processInfo.systemUptime
            if let known = readable, now - readableAt < 5 { return known }
            let value = FirstRunPermissions.messagesReadable()
            readable = value
            readableAt = now
            return value
        }
    }
    private static let contactsMemo = ContactsMemo()
}

/// A Brief row's trailing control (the Top 3's Needs you rows, and the proactive
/// Brief's to-dos and mail/text threads): a dim × that clears the row at once,
/// with no confirm step, plus a ✓ for Mark done when the row is a reminder, and
/// a moon for Later, which hides the row until tomorrow morning.
/// Never a sheet or alert (the panel doesn't take focus). While the service
/// works it says so; the row leaves only on its confirmation.
struct NeedsYouRowControls: View {
    let row: NeedsYouRow
    @ObservedObject var actions: NeedsYouActionsModel
    var onResize: () -> Void = {}
    /// After the service confirmed: read the day again.
    var onConfirmed: () async -> Void = {}
    /// Each icon's hit area; the Brief's lists use Theme.iconButtonSize (24 pt).
    var hitSize: CGFloat = 16
    /// Keep Later's, Mark done's and Clear's places when they aren't offered,
    /// so the icons line up down a list.
    var keepsSlots = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        HStack(spacing: 4) {
            if let link = row.chatLink { openChat(link) }
            controls
        }
        .fixedSize()
    }

    /// Opens the chat in its app (a WhatsApp, Slack or Discord row). Nothing is sent.
    private func openChat(_ link: URL) -> some View {
        Button { NSWorkspace.shared.open(link) } label: {
            Image(systemName: "arrow.up.right.square").font(.harbor(size: hitSize > 16 ? 10.5 : 9, weight: .semibold))
                .foregroundStyle(Theme.textMuted).frame(width: hitSize, height: hitSize).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Open this chat in its app")
        .accessibilityLabel("Open the chat for \u{201C}\(row.text)\u{201D}")
    }

    @ViewBuilder private var controls: some View {
        let offered = actions.actions(for: row)
        if offered.isEmpty {
            if keepsSlots { slot; slot; slot } else { EmptyView() }
        } else if let working = actions.busy[row.id] {
            HStack(spacing: 5) {
                ProgressView().controlSize(.mini)
                Text(working.progress).font(.harbor(size: 11.5)).foregroundStyle(Theme.textSecondary)
            }
            .fixedSize()
            .accessibilityElement(children: .combine)
            .accessibilityLabel(working.progress)
        } else {
            HStack(spacing: keepsSlots ? 0 : 4) {
                if offered.contains(.later) {
                    icon("moon.zzz", action: .later)
                } else if keepsSlots {
                    slot
                }
                if offered.contains(.markDone) {
                    icon("checkmark", action: .markDone)
                } else if keepsSlots {
                    slot
                }
                if offered.contains(.clear) {
                    icon("xmark", action: .clear)
                } else if keepsSlots {
                    slot
                }
            }
            .fixedSize()
        }
    }

    /// An empty icon place.
    private var slot: some View {
        Color.clear.frame(width: hitSize, height: hitSize).accessibilityHidden(true)
    }

    private func icon(_ symbol: String, action: NeedsYouRowAction) -> some View {
        Button { answer(action) } label: {
            Image(systemName: symbol).font(.harbor(size: hitSize > 16 ? 10.5 : 9, weight: .semibold))
                .foregroundStyle(Theme.textMuted).frame(width: hitSize, height: hitSize).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!actions.busy.isEmpty)
        .help(row.help(action))
        .accessibilityLabel(action.accessibilityLabel(row.text))
    }

    private func answer(_ action: NeedsYouRowAction) {
        if action == .later {
            // Gone at once, easing out while the next row takes its place;
            // nothing waits on the service and nothing is read again.
            withAnimation(Theme.Motion.panel(reduceMotion: reduceMotion)) { _ = actions.later(row) }
            onResize()
            return
        }
        Task {
            let confirmed = await actions.perform(action, on: row)
            onResize()
            if confirmed { await onConfirmed() }
        }
    }
}

/// The Brief is always today. Day's day picker moves the shared TodayModel to another
/// day; opening the Brief puts it back on today and remembers the day Day was showing,
/// so Day shows that day again when it opens (restore).
@MainActor
enum BriefFollowsToday {
    private(set) static var dayToRestore: Date?

    /// Moves the model back to today when it shows another day. True when it did.
    static func pin(_ today: TodayModel) -> Bool {
        guard !today.followsToday else { return false }
        dayToRestore = today.selectedDate
        today.returnToToday()
        return true
    }

    /// Day opened: the day it was showing before the Brief took over. True when it moved.
    static func restore(_ today: TodayModel) -> Bool {
        guard let date = dayToRestore else { return false }
        dayToRestore = nil
        today.selectDate(date)
        return true
    }

    /// Checks reset the memory.
    static func forget() { dayToRestore = nil }
}

/// Shows the Brief's footer except while READY FOR YOU's Emails tab is up.
/// Its own view, so a tab change redraws the footer and not the whole Brief.
private struct BriefFootGate<Content: View>: View {
    @ObservedObject var actions: ProactiveActions
    @ViewBuilder let content: () -> Content

    var body: some View {
        if !actions.emailsTabShown { content() }
    }
}

#if HARBOR_NOTCH_QA
import SwiftUI
import AppKit

// Renders the notch's Brief and Day tabs against a synthetic day and writes
// screenshots. Installs no AppDelegate and never contacts the Harbor service:
// TodayModel and AttentionModel answer from the fixture below.
//
//   swift build -Xswiftc -DHARBOR_NOTCH_QA && HARBOR_NOTCH_QA_OUT=/some/dir .build/debug/HarborApp
@MainActor
enum NotchQADriver {
    static let zone = TimeZone(identifier: "America/Los_Angeles")!

    static func run() {
        let outDir = URL(fileURLWithPath: ProcessInfo.processInfo.environment["HARBOR_NOTCH_QA_OUT"]
                         ?? FileManager.default.currentDirectoryPath, isDirectory: true)
        try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)
        let offscreen = ProcessInfo.processInfo.environment["HARBOR_QA_OFFSCREEN"] == "1"
        // HARBOR_NOTCH_QA_PAGES=1: only Permissions and Settings, measured (NotchQAPages).
        if ProcessInfo.processInfo.environment["HARBOR_NOTCH_QA_PAGES"] == "1" {
            NotchQAPages.run(outDir: outDir)
            return
        }
        // HARBOR_NOTCH_QA_IDEATE=1: the Ideate tab, the strip with wildcard tabs, the Tabs row (NotchQAIdeate).
        if ProcessInfo.processInfo.environment["HARBOR_NOTCH_QA_IDEATE"] == "1" {
            NotchQAIdeate.run(outDir: outDir)
            return
        }
        // HARBOR_NOTCH_QA_ONBOARDING=1: only the onboarding window's steps (NotchQAOnboarding).
        if ProcessInfo.processInfo.environment["HARBOR_NOTCH_QA_ONBOARDING"] == "1" {
            NotchQAOnboarding.run(outDir: outDir, offscreen: offscreen)
            return
        }
        let app = NSApplication.shared
        app.setActivationPolicy(offscreen ? .accessory : .regular)
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let midnight = calendar.startOfDay(for: Date())
        let now = midnight.addingTimeInterval(10 * 3600 + 32 * 60)
        let dayStart = midnight.timeIntervalSince1970
        func dayModel(_ proactive: ProactiveFixture, study: Bool = false, at clock: Date? = nil,
                      calendarFacts: Bool = false, noCalendar: Bool = false, week: Bool = false) -> TodayModel {
            let moment = clock ?? now
            return TodayModel(now: { moment }, timeZoneProvider: { zone }, transport: { request in
                let components = request.url.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: true) }
                let ok = { (body: String) in
                    (Data(body.utf8), HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
                }
                // Card fires, dismissals, to-do changes and Analyze now: answered here, never sent.
                if request.httpMethod == "POST", components?.path.hasPrefix("/assistant/proactive/") == true {
                    return ok(#"{"ok":true,"detail":"Done"}"#)
                }
                if components?.path == DayWeekReply.path {
                    // The week row's route: a stub week for the "-week" scenes; a
                    // service without the route (404) for every other scene.
                    let start = components?.queryItems?.first { $0.name == "start" }?.value ?? ""
                    guard week, let body = try? fixtureWeek(start: start, today: moment) else {
                        return (Data(#"{"detail":"Not Found"}"#.utf8),
                                HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
                    }
                    return ok(String(decoding: body, as: UTF8.self))
                }
                if components?.path == "/assistant/daily_summary/latest" {
                    // No kept summary: the "brief" scenes use the live one, "brief-nosummary" shows the note.
                    return (Data(#"{"detail":"no composed summary for that day"}"#.utf8),
                            HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
                }
                let body = components?.path == "/assistant/upcoming" ? try fixtureUpcoming(dayStart: dayStart)
                    : try fixturePlan(day: components?.queryItems?.first { $0.name == "day" }?.value ?? "", dayStart: dayStart,
                                      proactive: proactive, study: study, calendarFacts: calendarFacts,
                                      noCalendar: noCalendar)
                return (body, HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
            })
        }
        let today = dayModel(.ready)
        let working = dayModel(.working)
        let legacy = dayModel(.none)
        // The same day with school work from the Study tab: study blocks, school
        // deadlines and the Brief's SCHOOL line (only the "-study" scenes).
        let schoolDay = dayModel(.ready, study: true)
        // The Brief from before the proactive engine, with the same school work.
        let schoolLegacy = dayModel(.none, study: true)
        // The Day's week row and Next card (C3): the school day with its Calendar
        // events described (Open in Calendar, Move…), and the same day at 9:45 PM
        // with nothing left on the clock.
        let c3Day = dayModel(.ready, study: true, calendarFacts: true)
        let c3Late = dayModel(.ready, study: true, at: midnight.addingTimeInterval(21 * 3600 + 45 * 60), calendarFacts: true)
        // The school day with Calendar access off: reminders, school work and
        // plans caught in texts, and no word that the calendar is clear.
        let c3NoCalendar = dayModel(.ready, study: true, noCalendar: true)
        // The school day with the week read: a busy day, a free day, a day whose
        // calendar wasn't current, and the rest; the full-height week row.
        let c3Week = dayModel(.ready, study: true, calendarFacts: true, week: true)
        // Ready with a dozen more invented emails: the Emails board's columns scroll.
        let manyEmails = dayModel(.manyEmails)
        // The Emails board under its longest opened email, and with every email in one section.
        let emailsStress = dayModel(.emailsStress)
        let emailsWhenever = dayModel(.emailsWhenever)
        // Ready with Dana's email arrived this morning: READY's large card in Today and Earlier.
        let danaToday = dayModel(.danaToday)
        // Ready with one page only (Dana's drafted reply, from yesterday): no switch, no pager, EARLIER on its meta line.
        let lonePage = dayModel(.lonePage)
        // First-day states: a new user's empty day, the same day with Calendar,
        // Reminders, Mail and Messages unreadable, and the service still starting.
        func variantModel(_ variant: DayVariant) -> TodayModel {
            TodayModel(now: { now }, timeZoneProvider: { zone }, transport: { request in
                let components = request.url.flatMap { URLComponents(url: $0, resolvingAgainstBaseURL: true) }
                if variant == .starting { throw URLError(.cannotConnectToHost) }
                if components?.path == "/assistant/daily_summary/latest" {
                    return (Data(#"{"detail":"no composed summary for that day"}"#.utf8),
                            HTTPURLResponse(url: request.url!, statusCode: 404, httpVersion: nil, headerFields: nil)!)
                }
                let body = components?.path == "/assistant/upcoming" ? Data(#"{"commitments":[]}"#.utf8)
                    : try fixtureVariantPlan(variant, day: components?.queryItems?.first { $0.name == "day" }?.value ?? "",
                                             dayStart: dayStart)
                return (body, HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
            })
        }
        let dayOne = variantModel(.dayOne)
        let blocked = variantModel(.blocked)
        let blockedProactive = variantModel(.blockedProactive)
        let buildingBrief = variantModel(.building)
        let tidyTitle = variantModel(.tidyTitle)
        let starting = variantModel(.starting)
        starting.retrySleep = { _ in try await Task.sleep(for: .seconds(3600)) }
        let startingModel = OverlayModel()
        startingModel.serviceStarting = true
        let attention = AttentionModel(now: { now }, transport: { request in
            (try fixtureAttention(dayStart: dayStart),
             HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        })
        let stale = StaleRemindersModel(baseURL: URL(string: "http://fixture.invalid")!) { request in
            let rows: [[String: Any]] = [
                ["source_id": "s1", "title": "Return library book", "context": "Errands", "age_days": 9, "actions": ["keep", "delete"]],
                ["source_id": "s2", "title": "Look into summer internships", "context": "", "age_days": 12, "actions": ["keep", "delete"]],
            ]
            return (try JSONSerialization.data(withJSONObject: ["asks": rows]),
                    HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        }
        DayCards.qaUse(attention: attention, staleReminders: stale)
        // This driver has no AppDelegate. Own the same refresh lifecycle using
        // only its injected transports, instead of relying on a mounted tab.
        today.startBackgroundRefresh(afterRefresh: { await DayCards.refresh() })
        let model = OverlayModel()
        model.qaShow(brief: fixtureBrief)
        // READY FOR YOU: two things found in mail, and Harbor acting for you with
        // one thing added today. Neither reads the live service.
        MailMemoryCards.model = fixtureMailMemory(found: true)
        let noMail = fixtureMailMemory(found: false)
        ProactiveBriefSection.qaActing = fixtureActing(now: now)
        let width = SurfaceLayout.maxExpandedWidth
        // Each Brief scene keeps its own card and to-do state.
        func state(_ configure: (ProactiveActions) -> Void = { _ in }) -> ProactiveActions {
            let actions = ProactiveActions()
            configure(actions)
            return actions
        }
        // The Brief opens on the drafted reply, as it would after a cycle that wrote one.
        func briefState() -> ProactiveActions { state { $0.qaReset(hero: "card-ed") } }
        // The reply composer answers from its own canned fixture, never the service.
        BriefReplyHook.composer = { thread, close in
            AnyView(BriefReplyComposer(replyRef: thread.replyRef, account: thread.replyAccount, transport: { request in
                let draft = request.url?.lastPathComponent == "draft"
                let body: [String: Any] = draft
                    ? ["ok": true, "draft": "Hi Sam,\n\nThursday at 3 works for me. See you then.\n\nThanks,\nAlex",
                       "to": ["sam.rivera@example.com"], "cc": [], "subject": "Re: Coffee chat next week?", "account": "me",
                       "envelope": "qa", "can_send": true]
                    : ["ok": true, "status": "sent"]
                return (try JSONSerialization.data(withJSONObject: body),
                        HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
            }, onDismiss: close))
        }
        // Dana's drafted reply open (in Act now, the default section), then Act now's
        // header tapped: the state the board's tap rule leaves.
        func foldedCard(_ actions: ProactiveActions) {
            actions.qaReset(readyTab: "emails", emailHero: "card-ed")
            let tap = BriefReady.tapSection(.actNow, choice: .unset, counts: [.actNow: 1], emailIn: .actNow)
            actions.emailSection = tap.flatMap { BriefReady.sectionRaw($0.choice) }
            if tap?.closesEmail == true { actions.emailHeroID = nil }
        }
        // Built in pieces: one literal this long is past the type checker's limit on a slower machine.
        typealias Scene = (name: String, tab: NotchTab, view: () -> AnyView)
        var scenes: [Scene] = []
        scenes += [
            ("brief", .brief, { AnyView(NotchBriefView(model: model, today: today, actions: briefState())) }),
            ("brief-wide", .brief, { AnyView(NotchBriefView(model: model, today: today, actions: briefState(), wide: true)) }),
            // R6 side by side with school work, and with nothing in either zone.
            ("brief-wide-study", .brief, { AnyView(NotchBriefView(model: model, today: schoolDay, actions: briefState(), wide: true)) }),
            // Nothing ready: READY FOR YOU is one line, side by side and stacked.
            ("brief-wide-empty", .brief, { AnyView(NotchBriefView(model: model, today: blockedProactive, actions: state(), wide: true,
                                                                  mailMemory: noMail)) }),
            ("brief-empty", .brief, { AnyView(NotchBriefView(model: model, today: blockedProactive, actions: state(),
                                                             mailMemory: noMail)) }),
            // Analyze now tapped from that empty line: the engine hasn't reported working yet,
            // so READY FOR YOU shows "Starting…" and no Analyze now control beside it.
            // (Dated ahead: the scenes render one after another, and a tap counts as
            // waiting for only 30 seconds.)
            ("brief-empty-analyzing", .brief, { AnyView(NotchBriefView(model: model, today: blockedProactive,
                                                                       actions: state { $0.analyzeRequested = Date().addingTimeInterval(3600) },
                                                                       mailMemory: noMail)) }),
            // The first Brief still building: its one line says so, and no Analyze now
            // control (labelled or the sparkle) shows beside the cycle it would start.
            ("brief-building", .brief, { AnyView(NotchBriefView(model: model, today: buildingBrief, actions: state(),
                                                                mailMemory: noMail)) }),
            ("brief-wide-building", .brief, { AnyView(NotchBriefView(model: model, today: buildingBrief, actions: state(),
                                                                     wide: true, mailMemory: noMail)) }),
            ("brief-wide-empty-analyzing", .brief, { AnyView(NotchBriefView(model: model, today: blockedProactive,
                                                                            actions: state { $0.analyzeRequested = Date().addingTimeInterval(3600) },
                                                                            wide: true, mailMemory: noMail)) }),
            ("brief-todos", .brief, { AnyView(NotchBriefView(model: model, today: today, uncapped: true,
                                                             actions: state { $0.qaReset(openRow: "todos", showAll: true) })) }),
            ("brief-threads", .brief, { AnyView(NotchBriefView(model: model, today: today, uncapped: true,
                                                               actions: state { $0.qaReset(expanded: ["t-sam"], replying: "t-sam") })) }),
            ("brief-draft", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                             actions: state { $0.qaReset(openDraft: "card-ed", hero: "card-ed", readyTab: "emails", emailHero: "card-ed") })) }),
        ] as [Scene]
        scenes += [
            // A text Harbor made a to-do of, as a page of the large card (emails are on the Emails tab) (Day's Still to fit hands it over).
            ("brief-mailcard", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                actions: state { $0.qaReset(hero: BriefReady.todoPageID("todo-jo")) })) }),
            // READY FOR YOU's Emails tab: a few emails, Act now open, the other sections folded.
            ("brief-emails", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                              actions: state { $0.qaReset(readyTab: "emails") })) }),
            ("brief-emails-wide", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                   actions: state { $0.qaReset(readyTab: "emails") },
                                                                   wide: true)) }),
            // Dana's drafted reply opened above the board: who sent it and when, its subject, what it
            // says, the draft on up to three lines, ✕ to close it and Dismiss beside Edit.
            ("brief-emails-drafted", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                      actions: state { $0.qaReset(readyTab: "emails", emailHero: "card-ed") })) }),
            // More emails than a section shows: six, the rest a scroll away under "N more".
            ("brief-emails-many", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                   actions: state { $0.qaReset(readyTab: "emails") })) }),
            ("brief-emails-many-wide", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                        actions: state { $0.qaReset(readyTab: "emails") },
                                                                        wide: true)) }),
            // This week chosen: Act now folds to its senders.
            ("brief-emails-many-week", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                        actions: state { $0.qaReset(readyTab: "emails", emailSection: "thisWeek") })) }),
            // Every section folded by the person: three one-line headers, each naming who wrote.
            ("brief-emails-folded", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                     actions: state { $0.qaReset(readyTab: "emails", emailSection: BriefReady.foldedRaw) })) }),
            ("brief-emails-folded-wide", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                          actions: state { $0.qaReset(readyTab: "emails", emailSection: BriefReady.foldedRaw) },
                                                                          wide: true)) }),
            // Dana's drafted reply was open and its section (Act now) was folded: the card closed
            // with it (BriefReady.tapSection), so no card and that section folded.
            ("brief-emails-fold-closed", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                          actions: state(foldedCard))) }),
        ] as [Scene]
        scenes += [
            ("brief-emails-fold-closed-wide", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                               actions: state(foldedCard), wide: true)) }),
            // Every email in Whenever: Act now is empty, so Whenever opens by itself.
            ("brief-emails-one", .brief, { AnyView(NotchBriefView(model: model, today: emailsWhenever,
                                                                  actions: state { $0.qaReset(readyTab: "emails") })) }),
            ("brief-emails-one-wide", .brief, { AnyView(NotchBriefView(model: model, today: emailsWhenever,
                                                                       actions: state { $0.qaReset(readyTab: "emails") },
                                                                       wide: true)) }),
            // An email to read opened above the board: its ✕ closes it, Done still clears it.
            ("brief-emails-open-read", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                        actions: state { $0.qaReset(readyTab: "emails", emailHero: BriefReady.emailPageID("t-sam")) })) }),
            // The board at the notch's wide size, one email open above it.
            ("brief-emails-drafted-wide", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                                           actions: state { $0.qaReset(readyTab: "emails", emailHero: "card-ed") },
                                                                           wide: true)) }),
            // An opened email over a full board, both at the notch's cap.
            ("brief-emails-many-drafted", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                           actions: state { $0.qaReset(readyTab: "emails", emailHero: "card-ed") })) }),
            ("brief-emails-many-drafted-wide", .brief, { AnyView(NotchBriefView(model: model, today: manyEmails,
                                                                                actions: state { $0.qaReset(readyTab: "emails", emailHero: "card-ed") },
                                                                                wide: true)) }),
            // The longest opened email (a ~120-character subject, a long summary, sender and draft) over a
            // full board, inside the panel's capped scroll on the smaller (878 pt) screen: it must fit whole.
            emailCapScene("brief-emails-stress", model: model, today: emailsStress, wide: false, state: state),
            emailCapScene("brief-emails-stress-wide", model: model, today: emailsStress, wide: true, state: state),
            ("brief-working", .brief, { AnyView(NotchBriefView(model: model, today: working, actions: state())) }),
            ("brief-judge", .brief, { AnyView(NotchBriefView(model: model, today: today,
                                                             actions: state { $0.qaReset(account: judgeAccount) })) }),
            ("brief-legacy", .brief, { AnyView(NotchBriefView(model: model, today: legacy, open: nil)) }),
        ] as [Scene]
        scenes += [
            ("day", .day, { AnyView(NotchDayView(model: model, today: today)) }),
            ("brief-dayone", .brief, { AnyView(NotchBriefView(model: model, today: dayOne, open: nil)) }),
            ("day-dayone", .day, { AnyView(NotchDayView(model: model, today: dayOne)) }),
            ("brief-blocked", .brief, { AnyView(NotchBriefView(model: model, today: blocked, open: nil)) }),
            ("brief-blocked-proactive", .brief, { AnyView(NotchBriefView(model: model, today: blockedProactive, actions: state())) }),
            ("day-blocked", .day, { AnyView(NotchDayView(model: model, today: blocked)) }),
            ("day-starting", .day, { AnyView(NotchDayView(model: startingModel, today: starting)) }),
            ("brief-study", .brief, { AnyView(NotchBriefView(model: model, today: schoolDay, actions: briefState())) }),
            ("day-study", .day, { AnyView(NotchDayView(model: model, today: schoolDay)) }),
            // The Day in the wide panel: two halves, the left up to Old reminders.
            ("day-wide", .day, { AnyView(NotchDayView(model: model, today: today, wide: true)) }),
        ] as [Scene]
        scenes += [
            ("day-wide-study", .day, { AnyView(NotchDayView(model: model, today: schoolDay, wide: true)) }),
            ("day-wide-empty", .day, { AnyView(NotchDayView(model: model, today: blockedProactive, wide: true)) }),
            ("day-c3-wide", .day, { AnyView(NotchDayView(model: model, today: c3Day, wide: true)) }),
            ("day-c3", .day, { AnyView(NotchDayView(model: model, today: c3Day)) }),
            ("day-c3-empty", .day, { AnyView(NotchDayView(model: model, today: c3Late)) }),
            ("day-c3-empty-wide", .day, { AnyView(NotchDayView(model: model, today: c3Late, wide: true)) }),
            // Calendar unreadable: no load is known for any day, so all seven show their date alone.
            ("day-c3-noweek", .day, { AnyView(NotchDayView(model: model, today: blocked)) }),
            ("day-c3-nocalendar", .day, { AnyView(NotchDayView(model: model, today: c3NoCalendar)) }),
            ("day-c3-nocalendar-wide", .day, { AnyView(NotchDayView(model: model, today: c3NoCalendar, wide: true)) }),
            ("day-c3-week", .day, { AnyView(NotchDayView(model: model, today: c3Week)) }),
        ] as [Scene]
        scenes += [
            ("day-c3-week-wide", .day, { AnyView(NotchDayView(model: model, today: c3Week, wide: true)) }),
            ("brief-legacy-study", .brief, { AnyView(NotchBriefView(model: model, today: schoolLegacy, open: nil)) }),
            // READY's large card split into Today (Dana's drafted reply) and Earlier: the switch
            // beside the pager on the card's one top row (stacked), always on the row above it side by side.
            ("brief-groups", .brief, { AnyView(NotchBriefView(model: model, today: danaToday, actions: briefState())) }),
            ("brief-groups-wide", .brief, { AnyView(NotchBriefView(model: model, today: danaToday, actions: briefState(), wide: true)) }),
            // Every page from before today (the plain demo day): the switch still shows, "Today 0" muted
            // and disabled, EARLIER on the meta line and the counter within Earlier.
            ("brief-groups-earlier", .brief, { AnyView(NotchBriefView(model: model, today: today, actions: briefState())) }),
            ("brief-groups-earlier-wide", .brief, { AnyView(NotchBriefView(model: model, today: today, actions: briefState(), wide: true)) }),
            // One page: no switch and no pager, EARLIER still on its meta line.
            ("brief-groups-single", .brief, { AnyView(NotchBriefView(model: model, today: lonePage, actions: briefState())) }),
            ("brief-groups-single-wide", .brief, { AnyView(NotchBriefView(model: model, today: lonePage, actions: briefState(), wide: true)) }),
        ] as [Scene]
        // The same top row on an Earlier page (a card, then a to-do with Later) as on Today's
        // drafted reply (brief-groups): the switch, the pager and ✕ in the same places.
        scenes += [
            ("brief-head-earlier-draft", .brief, { AnyView(NotchBriefView(model: model, today: danaToday, actions: state { $0.qaReset(hero: "card-exam") })) }),
            ("brief-head-earlier-draft-wide", .brief, { AnyView(NotchBriefView(model: model, today: danaToday, actions: state { $0.qaReset(hero: "card-exam") }, wide: true)) }),
            ("brief-head-earlier-todo", .brief, { AnyView(NotchBriefView(model: model, today: danaToday, actions: state { $0.qaReset(hero: "todo:todo-sam") })) }),
            ("brief-head-earlier-todo-wide", .brief, { AnyView(NotchBriefView(model: model, today: danaToday, actions: state { $0.qaReset(hero: "todo:todo-sam") }, wide: true)) }),
        ] as [Scene]
        // A reply with headings, as Ask and Ideate draw it (MarkdownView): titles, never a
        // literal "#", at the panel's width and at half of it.
        let headed = "# Weekend plan\nTwo days, one bag.\n\n## Saturday\n- Farmers market at 9\n- Lunch by the water\n\n"
            + "### If it rains\nThe museum is open until 6, and the long title of this section wraps onto a second line cleanly.\n\n"
            + "## Sunday\n1. Sleep in\n2. Pack for #teamday (a hashtag stays text)"
        scenes += [
            // Day shows the service's tidied titles: the sentence, the reminder's row, an event.
            ("day-tidy-titles", .day, { AnyView(NotchDayView(model: model, today: tidyTitle)) }),
            ("day-tidy-titles-wide", .day, { AnyView(NotchDayView(model: model, today: tidyTitle, wide: true)) }),
            ("markdown-headings", .ask, { AnyView(MarkdownView(text: headed).frame(maxWidth: .infinity, alignment: .leading)) }),
            ("markdown-headings-half", .ask, { AnyView(MarkdownView(text: headed).frame(width: 300, alignment: .leading)
                                                          .frame(maxWidth: .infinity, alignment: .leading)) }),
        ] as [Scene]
        scenes += NotchQASetup.scenes()
        scenes += panelScenes(model: model, manyEmails: manyEmails, state: state)
            + studyScenes(model: model)
        for scene in scenes {
            let name = scene.name
            // The Brief's and the Day's two columns render at the wide panel's width.
            let sceneWidth = name.hasPrefix("brief-wide") || name.hasPrefix("day-wide") || name.hasSuffix("-wide")
                ? SurfaceLayout.wideExpandedWidth : width
            let window = NSWindow(contentRect: NSRect(x: 80, y: 80, width: sceneWidth, height: 760),
                                  styleMask: [.borderless], backing: .buffered, defer: false)
            let content = VStack(alignment: .leading, spacing: 0) {
                scene.view()
            }
            .padding(EdgeInsets(top: 18, leading: 22, bottom: 16, trailing: 22))
            .frame(width: sceneWidth, alignment: .topLeading)
            .background(Theme.surface)
            .environment(\.colorScheme, .dark)
            let host = NSHostingView(rootView: content)
            window.contentView = host
            window.setContentSize(host.fittingSize)
            if !offscreen { window.makeKeyAndOrderFront(nil) }
            windows[name] = window
        }
        quickSettings(width: width, model: model, offscreen: offscreen)
        permissionPages(width: width, offscreen: offscreen)
        if !offscreen { app.activate(ignoringOtherApps: true) }
        Task { @MainActor in
            await working.refresh()
            await legacy.refresh()
            await legacy.refreshUpcoming()
            for variant in [dayOne, blocked, blockedProactive, buildingBrief, tidyTitle] {
                await variant.refresh()
                await variant.refreshUpcoming()
                await variant.refreshStoredBrief()
            }
            await starting.refresh()
            // The "-study" scenes' days load like the rest (they rendered "Starting Harbor…" before).
            for school in [schoolDay, schoolLegacy, c3Day, c3Late, c3NoCalendar, c3Week, manyEmails, emailsStress, emailsWhenever] {
                await school.refresh()
                await school.refreshUpcoming()
                await school.refreshStoredBrief()
            }
            for grouped in [danaToday, lonePage] {
                await grouped.refresh()
                await grouped.refreshUpcoming()
                await grouped.refreshStoredBrief()
            }
            // The week read before the first frame, so its row opens full height.
            if let plan = c3Week.currentPlan {
                var weekCalendar = Calendar(identifier: .gregorian)
                weekCalendar.timeZone = zone
                weekCalendar.firstWeekday = weekCalendar.component(.weekday, from: now)
                let dates = DayWeek.dates(containing: now, calendar: weekCalendar)
                await c3Week.refreshWeek(start: DayWeek.start(of: now, calendar: weekCalendar),
                                         days: DayWeek.keys(dates, calendar: weekCalendar), revision: plan.revision)
                // The scene windows exist before the read: their rows opened
                // compact. Shown as the next opening would be, full height.
                c3Week.weekRowClosed()
            }
            let deadline = Date().addingTimeInterval(5)
            @MainActor func populated() -> Bool {
                today.currentPlan?.workspace?.proactive?.cards.count == 4 && today.upcomingReply != nil && today.storedBriefChecked &&
                working.currentPlan?.workspace?.proactive?.isWorking == true &&
                legacy.currentPlan?.workspace != nil && legacy.currentPlan?.workspace?.proactive == nil &&
                dayOne.currentPlan != nil && blocked.currentPlan?.unreadSources.count == 4 &&
                blockedProactive.currentPlan?.workspace?.proactive?.hasReadNothing == true &&
                starting.currentPlan == nil && starting.error.isEmpty &&
                attention.items.count == 1 && stale.asks.count == 2 &&
                schoolDay.currentPlan?.study?.upcoming.isEmpty == false &&
                schoolLegacy.currentPlan?.study?.upcoming.isEmpty == false &&
                c3Day.currentPlan?.displayBlocks.contains { $0.calendarEvent != nil } == true &&
                c3Late.currentPlan != nil &&
                c3NoCalendar.currentPlan?.calendarState == .unread &&
                c3Week.weekReply?.days.count == 7 &&
                (manyEmails.currentPlan?.workspace?.proactive?.threads.count ?? 0) > 12 &&
                (emailsStress.currentPlan?.workspace?.proactive?.threads.count ?? 0) > 12 &&
                emailsWhenever.currentPlan?.workspace?.proactive?.cards.count == 3 &&
                danaToday.currentPlan?.workspace?.proactive?.cards.count == 4 &&
                lonePage.currentPlan?.workspace?.proactive?.cards.count == 2
            }
            while !populated() && Date() < deadline {
                try? await Task.sleep(for: .milliseconds(20))
            }
            precondition(populated(), "Notch fixtures must populate Brief, Day and shared cards before capture")
            print("Notch fixture population: passed")
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            for (name, window) in windows {
                guard let view = window.contentView else { continue }
                window.setContentSize(view.fittingSize)
                view.layoutSubtreeIfNeeded()
                try? await Task.sleep(nanoseconds: 400_000_000)
                if let actions = panelReplies[name] {
                    actions.replying = "t-x1"
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    window.setContentSize(view.fittingSize)
                    view.layoutSubtreeIfNeeded()
                    try? await Task.sleep(nanoseconds: 400_000_000)
                }
                if let cap = emailFitCaps[name] {
                    // The Emails board under its longest opened email fits the panel's cap
                    // whole: nothing past the cap, so nothing to scroll to or cut off.
                    let scroll = tabScrollView(in: view)
                    precondition(scroll != nil, "\(name): Brief must sit in a scroll view")
                    if let scroll, let document = scroll.documentView {
                        precondition(document.frame.height <= cap + 0.5,
                                     "\(name): content \(Int(document.frame.height)) pt passes the cap \(Int(cap)) pt")
                        print("\(name): cap \(Int(cap)) pt, content \(Int(document.frame.height)) pt")
                    }
                }
                if let limit = panelLimits[name] {
                    // The panel never passes the display's room, and what it holds
                    // past the cap is reachable by scrolling to the end.
                    precondition(view.bounds.height <= limit + 0.5,
                                 "\(name): \(view.bounds.height) pt passes the panel's \(limit) pt")
                    let scroll = tabScrollView(in: view)
                    precondition(scroll != nil, "\(name): Brief must sit in a scroll view")
                    if let scroll, let document = scroll.documentView {
                        let overflow = document.frame.height - scroll.contentView.bounds.height
                        // On the largest display the same Brief fits whole: nothing to scroll to.
                        precondition(overflow > 0 || panelFitsWhole.contains(name), "\(name): the fixture must overflow the cap (content \(Int(document.frame.height)) pt, cap \(Int(scroll.contentView.bounds.height)) pt)")
                        if name.hasSuffix("-end"), overflow > 0 {
                            scroll.contentView.scroll(to: NSPoint(x: 0, y: document.isFlipped ? overflow : 0))
                            scroll.reflectScrolledClipView(scroll.contentView)
                            try? await Task.sleep(nanoseconds: 300_000_000)
                        }
                        print("\(name): cap \(Int(scroll.frame.height)) pt, content \(Int(document.frame.height)) pt")
                    }
                }
                guard let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { continue }
                view.cacheDisplay(in: view.bounds, to: rep)
                try? rep.representation(using: .png, properties: [:])?.write(to: outDir.appendingPathComponent("notch-\(name).png"))
                print("notch-\(name): \(Int(view.bounds.width))×\(Int(view.bounds.height)) pt")
            }
            today.stopBackgroundRefresh()
            app.terminate(nil)
        }
        app.run()
    }

    private static var windows: [String: NSWindow] = [:]
    /// The panel scenes' tallest allowed render, by scene name.
    private static var panelLimits: [String: CGFloat] = [:]
    /// Panel scenes on a display tall enough to hold the fixture without scrolling.
    private static var panelFitsWhole: Set<String> = []
    /// The Emails stress scenes' tab cap, by scene name: their content must fit under it.
    private static var emailFitCaps: [String: CGFloat] = [:]
    /// Panel scenes whose reply composer opens just before capture.
    private static var panelReplies: [String: ProactiveActions] = [:]

    /// The Brief as the panel holds it on a 14" MacBook Pro's default (982 pt)
    /// and larger-text (878 pt) screens: a header-sized band, then the tab's
    /// capped scroll (OverlayView.tabScroll), with a reply composer and a draft
    /// open and every thread shown, so it overflows. "-end" is scrolled to the end;
    /// "-reveal" opens the composer after layout, which scrolls it into sight.
    static func panelScenes(model: OverlayModel, manyEmails: TodayModel,
                            state: @escaping ((ProactiveActions) -> Void) -> ProactiveActions)
        -> [(name: String, tab: NotchTab, view: () -> AnyView)] {
        let header: CGFloat = 30
        var scenes: [(name: String, tab: NotchTab, view: () -> AnyView)] = []
        // The 14" Pro's default and larger text, then the smallest scaled mode Harbor opens on
        // and the largest (a 16" Pro at More Space).
        for (w, h) in [(1512, 982), (1352, 878), (1147, 745), (2056, 1329)] as [(CGFloat, CGFloat)] {
            let side = (w - 185) / 2
            let layout = SurfaceLayout.make(for: DisplayMetrics(
                frame: CGRect(x: 0, y: 0, width: w, height: h),
                visibleFrame: CGRect(x: 0, y: 0, width: w, height: h - 32),
                safeAreaTop: 32, auxLeftWidth: side, auxRightWidth: side, isBuiltIn: true))
            for suffix in ["", "-end", "-reveal"] {
                let name = "brief-panel-\(Int(h))\(suffix)"
                panelLimits[name] = layout.maxPanelHeight
                if h >= 1300 { panelFitsWhole.insert(name) }
                scenes.append((name, .brief, {
                    // "-reveal" opens the composer only once the panel is laid out,
                    // as a Reply tap does, and must scroll it fully into sight.
                    let reveal = suffix == "-reveal"
                    let actions = state {
                        // Riley's email needs a reply (and has no drafted card), so it is a page
                        // of READY FOR YOU's Ready tab; its reply opens there. The Ready tab, not
                        // Emails: the Emails board is short by design (three rows a column, no
                        // YOUR LISTS), so it can't overflow. The texts in NEEDS ATTENTION open
                        // too, and what was skipped, so the Brief overflows the cap.
                        $0.qaReset(openDraft: "card-ed", expanded: ["t-x1", "t-jo", "t-lee-park"],
                                   replying: reveal ? nil : "t-x1",
                                   hero: BriefReady.emailPageID("t-x1"), showAll: true, readyTab: "ready")
                        $0.showAllThreads = true
                        $0.showAllReady = true
                        $0.showSkipped = true
                    }
                    if reveal { panelReplies[name] = actions }
                    return AnyView(VStack(alignment: .leading, spacing: 0) {
                        Text("HEADER (fixed) · \(Int(w))×\(Int(h)) pt · panel ≤ \(Int(layout.maxPanelHeight))")
                            .font(.harbor(size: 11, design: .monospaced)).foregroundStyle(Theme.textMuted)
                            .frame(maxWidth: .infinity, minHeight: header, maxHeight: header, alignment: .leading)
                        CappedScroll(cap: layout.tabScrollCap(headerHeight: header), reveals: true) {
                            NotchBriefView(model: model, today: manyEmails, actions: actions)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .padding(.top, SurfaceLayout.tabTopPadding)
                    }
                    // The driver pads every scene 18 pt; the panel's top inset is the notch's.
                    .padding(.top, layout.contentTopInset - 18))
                }))
            }
        }
        return scenes
    }

    /// A chosen Emails tab with Dana's email opened, as the panel holds it on the
    /// smaller (878 pt) screen: a header-sized band, then the tab's capped scroll.
    static func emailCapScene(_ name: String, model: OverlayModel, today: TodayModel, wide: Bool,
                              state: @escaping ((ProactiveActions) -> Void) -> ProactiveActions)
        -> (name: String, tab: NotchTab, view: () -> AnyView) {
        let header: CGFloat = 30
        let (w, h): (CGFloat, CGFloat) = (1352, 878)
        let side = (w - 185) / 2
        let layout = SurfaceLayout.make(for: DisplayMetrics(
            frame: CGRect(x: 0, y: 0, width: w, height: h),
            visibleFrame: CGRect(x: 0, y: 0, width: w, height: h - 32),
            safeAreaTop: 32, auxLeftWidth: side, auxRightWidth: side, isBuiltIn: true))
        let cap = layout.tabScrollCap(headerHeight: header)
        emailFitCaps[name] = cap
        return (name, .brief, {
            let actions = state { $0.qaReset(readyTab: "emails", emailHero: "card-ed") }
            return AnyView(VStack(alignment: .leading, spacing: 0) {
                Text("HEADER (fixed) · \(Int(w))×\(Int(h)) pt · tab cap \(Int(cap))")
                    .font(.harbor(size: 11, design: .monospaced)).foregroundStyle(Theme.textMuted)
                    .frame(maxWidth: .infinity, minHeight: header, maxHeight: header, alignment: .leading)
                CappedScroll(cap: cap, reveals: true) {
                    NotchBriefView(model: model, today: today, actions: actions, wide: wide)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.top, SurfaceLayout.tabTopPadding)
            }
            .padding(.top, layout.contentTopInset - 18))
        })
    }

    /// The outermost vertical scroll view: the tab's, not an opened row's.
    private static func tabScrollView(in view: NSView) -> NSScrollView? {
        if let scroll = view as? NSScrollView { return scroll }
        for sub in view.subviews { if let found = tabScrollView(in: sub) { return found } }
        return nil
    }

    /// Settings, each section with every switch known; Privacy with Full access
    /// unconfirmed; Brief with the morning time list open; and the Models section's
    /// Cloud, Local app and Advanced pages. Also measured with the notch header.
    static func quickSettings(width: CGFloat, model: OverlayModel, offscreen: Bool = false) {
        model.qaShow(modelMemory: ModelMemory(models: [.init(id: "Mellum2.1-8B-oQ4e", bytes: 7_301_444_403)]))
        // One connected account, invented, for Privacy's Google accounts.
        let google = NotchGoogleModel()
        google.status.clientSource = "builtin"
        google.status.accounts = [GoogleStatus.Account(id: "sam@example.com", state: .connected, message: "",
                                                       detail: "", lastSync: Date(timeIntervalSinceNow: -600),
                                                       calendar: true)]
        google.loaded = true
        let renders: [(name: String, section: QuickSettingsSection, unconfirmed: Bool, preset: NotchSettingsPreset)] = [
            ("settings", .general, false, NotchSettingsPreset()),
            ("settings-unconfirmed", .privacy, true, NotchSettingsPreset()),
            ("settings-brief-hours", .schedule, false, NotchSettingsPreset(picking: .morning)),
            ("settings-models", .models, false, NotchSettingsPreset(modelsPage: .overview)),
            ("settings-models-cloud", .models, false, NotchSettingsPreset(modelsPage: .cloud)),
            ("settings-models-local", .models, false, NotchSettingsPreset(modelsPage: .local)),
            ("settings-models-advanced", .models, false, NotchSettingsPreset(modelsPage: .advanced)),
            ("settings-apps", .accounts, false, NotchSettingsPreset(accountsPage: .platform("slack"),
                                                                   apps: PlatformsModel.sample(known: true),
                                                                   appsPicking: "slack")),
            ("settings-privacy", .privacy, false, NotchSettingsPreset(google: google)),
            ("settings-advanced", .privacy, false, NotchSettingsPreset()),
            ("settings-advanced-open", .privacy, false,
             NotchSettingsPreset(troubleshootingOpen: true, advancedOpen: Set(NotchAdvancedGroup.allCases))),
        ]
        for render in renders {
            let name = render.name
            let unconfirmed = render.unconfirmed
            let loader = SettingsLoader()
            loader.qaShow(fullAccess: unconfirmed ? nil : true,
                          briefTimes: HarborClient.BriefTimes(morning: 8, evening: 20),
                          saveWhenAway: unconfirmed ? nil : true, saveMemory: unconfirmed ? nil : true,
                          humanizer: unconfirmed ? nil : false)
            loader.behaviorEnabled = unconfirmed ? nil : true
            let window = NSWindow(contentRect: NSRect(x: 80, y: 80, width: width, height: 760),
                                  styleMask: [.borderless], backing: .buffered, defer: false)
            let content = VStack(alignment: .leading, spacing: 0) {
                // The notch header (orb, tabs, buttons) is about 44 pt tall.
                Color.clear.frame(height: 44)
                QuickSettingsView(model: model, settings: loader, refreshes: false,
                                  section: render.section, preset: render.preset).padding(.top, 12)
            }
            .padding(EdgeInsets(top: 18, leading: 22, bottom: 16, trailing: 22))
            .frame(width: width, alignment: .topLeading)
            .background(Theme.surface)
            .environment(\.colorScheme, .dark)
            let host = NSHostingView(rootView: content)
            window.contentView = host
            window.setContentSize(host.fittingSize)
            if !offscreen { window.makeKeyAndOrderFront(nil) }
            windows[name] = window
        }
    }

    /// The permission page, each state a row can be in. `narrow` is the panel on
    /// the smallest screen it opens on (SurfaceLayout's 320 pt floor), `light` the
    /// same page with the Mac in light appearance, which the notch's tokens ignore.
    static func permissionPages(width: CGFloat, offscreen: Bool = false) {
        typealias Item = FirstRunPermissions.Item
        var every: [Item: FirstRunPermissions.State] = [.calendar: .notAsked, .reminders: .notAllowed, .mail: .allowed,
            .messages: .notAsked, .fullDiskAccess: .notAllowed, .contacts: .notAsked, .notifications: .allowed,
            .screenRecording: .notAsked, .accessibility: .notAllowed]
        var off = every
        off[.fullDiskAccess] = .notAllowed
        every[.calendar] = .allowed
        let scenes: [(name: String, focus: Item?, states: [Item: FirstRunPermissions.State], asking: Set<Item>,
                      waiting: Set<Item>, readable: Bool, width: CGFloat, scheme: ColorScheme)] = [
            ("permission-calendar", .calendar, off, [], [], true, width, .dark),
            ("permission-calendar-allowed", .calendar, every, [], [], true, width, .dark),
            ("permission-fda", .fullDiskAccess, off, [], [], true, width, .dark),
            ("permission-mail-waiting", .mail, off.merging([.mail: .notAsked]) { $1 }, [], [.mail], true, width, .dark),
            ("permission-asking", .reminders, off.merging([.reminders: .notAsked]) { $1 }, [.reminders], [], true, width, .dark),
            ("permission-contacts-waits", .contacts, off, [], [], false, width, .dark),
            ("permission-list", nil, off, [], [], true, width, .dark),
            ("permission-fda-narrow", .fullDiskAccess, off, [], [], true, 320, .dark),
            ("permission-screen-narrow", .screenRecording, off, [], [], true, 320, .dark),
            ("permission-calendar-light", .calendar, off, [], [], true, width, .light),
        ]
        for scene in scenes {
            let pageModel = OverlayModel()
            pageModel.tab = .brief
            pageModel.permissionPage.opened(focus: scene.focus)
            pageModel.permissionPage.access.qaShow(states: scene.states, asking: scene.asking, waiting: scene.waiting,
                                                   messagesReadable: scene.readable)
            let window = NSWindow(contentRect: NSRect(x: 80, y: 80, width: scene.width, height: 760),
                                  styleMask: [.borderless], backing: .buffered, defer: false)
            let content = VStack(alignment: .leading, spacing: 0) {
                Color.clear.frame(height: 44)
                NotchPermissionsView(model: pageModel).padding(.top, 12)
            }
            .padding(EdgeInsets(top: 18, leading: 22, bottom: 16, trailing: 22))
            .frame(width: scene.width, alignment: .topLeading)
            .background(Theme.surface)
            .environment(\.colorScheme, scene.scheme)
            let host = NSHostingView(rootView: content)
            window.contentView = host
            window.setContentSize(host.fittingSize)
            if !offscreen { window.makeKeyAndOrderFront(nil) }
            windows[scene.name] = window
            permissionModels.append(pageModel)
        }
    }
    /// The page's models outlive the capture, as the windows do.
    private static var permissionModels: [OverlayModel] = []

    /// Which `workspace.proactive` the fixture carries.
    /// `manyEmails` is `ready` with more invented emails, so every board column passes three rows and scrolls.
    /// `danaToday` is `ready` with Dana's email arrived this morning, so READY's large card has Today and Earlier.
    /// `emailsStress` is `manyEmails` with Dana's email at its longest (subject, summary, sender, draft), and
    /// `emailsWhenever` holds only older emails to read, so the board's only section is Whenever.
    /// `lonePage` is `ready` cut to Dana's drafted reply (and what Harbor added), so READY's large card has one page.
    enum ProactiveFixture { case ready, working, none, manyEmails, danaToday, emailsStress, emailsWhenever, lonePage }

    /// A first-day state: `dayOne` is a new user's empty day with every source
    /// read; `blocked` is that day with Calendar and Reminders access off and
    /// Mail and Messages unreadable; `building` is the first Brief still being
    /// built (nothing read yet, its sources coming in); `starting` never answers (cold launch).
    enum DayVariant { case dayOne, blocked, blockedProactive, building, tidyTitle, starting }

    static func fixtureVariantPlan(_ variant: DayVariant, day: String, dayStart: Double) throws -> Data {
        func at(_ h: Double) -> Double { dayStart + h * 3600 }
        let isBlocked = variant == .blocked || variant == .blockedProactive
        let coverage: [[String: Any]] = isBlocked ? [
            ["source": "calendar", "ready": false, "detail": "", "inspected": 0, "omitted": 0, "state": "unavailable",
             "blocked": "calendar_access",
             "reason": "Calendar access is off for Harbor. Turn on Calendar for Harbor in System Settings > Privacy & Security > Calendars."],
            ["source": "reminders", "ready": false, "detail": "", "inspected": 0, "omitted": 0, "state": "unavailable",
             "blocked": "reminders_access"],
            ["source": "email", "ready": false, "detail": "", "inspected": 0, "omitted": 0, "state": "unavailable",
             "blocked": "mail_closed"],
            ["source": "messages", "ready": false, "detail": "", "inspected": 0, "omitted": 0, "state": "unavailable",
             "blocked": "full_disk_access"],
        ] : ["calendar", "reminders", "email", "messages"].map {
            ["source": $0, "ready": true, "detail": "", "inspected": 0, "omitted": 0]
        }
        var workspace: [String: Any] = [
            "attention": [], "attention_omitted": 0, "needs_you": ["items": [], "more": 0],
            "source_coverage": coverage, "behavior_detail": "", "explanation": "",
            "proposed_plan": ["blocks": [], "unscheduled": [],
                              "warnings": isBlocked ? ["Calendar is not current. Flexible tasks are waiting for a successful sync.",
                                                       "Reminders are not current; some deadlines may be missing."] : []],
        ]
        if variant == .blockedProactive {
            // The proactive Brief on the same day: nothing read, so no all-clear.
            workspace["proactive"] = [
                "state": "ready", "as_of": at(10.3), "accounts": [String](), "owner": ["id": "me", "label": "Alex"],
                "lede": "Harbor can't see your calendar yet.", "summary": "Harbor can't see your calendar yet.",
                "stats": ["read": 0, "found": 0, "drafted": 0], "cards": [], "todos": [], "threads": [],
                "unread": ["calendar", "reminders", "email", "messages"],
            ] as [String: Any]
        }
        if variant == .building {
            // The first Brief, started on its own at the end of setup: still building.
            workspace["proactive"] = [
                "state": "ready", "as_of": at(10.3), "accounts": [String](), "owner": ["id": "me", "label": "Alex"],
                "lede": "", "summary": "", "stats": ["read": 0, "found": 0, "drafted": 0],
                "cards": [], "todos": [], "threads": [], "unread": [String](),
                "building": true, "building_for": ["email", "messages", "calendar"], "late": [String](),
            ] as [String: Any]
        }
        if variant == .tidyTitle {
            // A reminder typed in a hurry, with the service's tidied forms beside the raw
            // title (display_title on the row, summary_title in the sentence). Invented.
            workspace["attention"] = [[
                "id": "sam-call", "source": "reminders", "title": "call Sam after the flight lands at 2PM tmrow",
                "display_title": "Call Sam after the flight lands", "summary_title": "Call Sam after the flight lands at 2:00 PM",
                "reason": "", "quote": "", "due_ts": at(14), "priority": 1, "reference": "reminders:sam-call",
                "suggested_minutes": 25, "needs_review": false,
            ] as [String: Any]]
        }
        func source(_ blockedKind: String) -> [String: Any] {
            isBlocked ? ["ready": false, "last_sync": at(10.4), "state": "unavailable", "blocked": blockedKind,
                         "reason": blockedKind == "calendar_access"
                             ? "Calendar access is off for Harbor. Turn on Calendar for Harbor in System Settings > Privacy & Security > Calendars."
                             : "Reminders access is off for Harbor. Turn on Reminders for Harbor in System Settings > Privacy & Security > Reminders."]
                : ["ready": true, "last_sync": at(10.4), "reason": "Up to date", "state": "ready"]
        }
        let payload: [String: Any] = [
            "day": day, "timezone": zone.identifier, "generated_at": at(10.5), "revision": 0, "provisional": isBlocked,
            "warnings": [], "tasks": [],
            "blocks": variant == .tidyTitle ? [[
                "id": "gym-raw", "title": "gym w/ priya 6pm??", "display_title": "Gym with Priya", "start": at(18), "end": at(19),
                "kind": "calendar", "warnings": [String](),
            ] as [String: Any]] : [],
            "deadlines": [], "all_day": [], "unscheduled": [],
            "sources": ["calendar": source("calendar_access"), "reminders": source("reminders_access")],
            "preferences": ["start_minute": 540, "end_minute": 1080, "not_before": NSNull()],
            "workspace": workspace,
        ]
        return try JSONSerialization.data(withJSONObject: payload)
    }

    static let judgeAccount = "judge.demo@gmail.com"

    /// "Found in your mail" in its live mode: two invented reminders, or none.
    /// Due dates are counted from today, as the rows label them.
    static func fixtureMailMemory(found: Bool) -> MailMemoryModel {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.dateFormat = "yyyy-MM-dd"
        func day(_ offset: Int) -> String { format.string(from: Date().addingTimeInterval(Double(offset) * 86_400)) }
        let rows: [[String: Any]] = [
            ["id": 1, "what": "Housing rent due", "due": day(6), "precision": "day", "quote": "",
             "from": "Campus Housing", "subject": "Rent reminder", "message_id": "<rent-11@example.edu>",
             "actions": ["accept", "dismiss"]],
            ["id": 2, "what": "StreamBox subscription expires", "due": day(9), "precision": "day", "quote": "",
             "from": "StreamBox", "subject": "Your plan renews soon", "message_id": "<plan-2@example.com>",
             "actions": ["accept", "dismiss"]],
        ]
        return MailMemoryModel(baseURL: URL(string: "http://fixture.invalid")!, transport: { request in
            let body: [String: Any] = ["mode": "live", "suggestions": found ? rows : []]
            return (try JSONSerialization.data(withJSONObject: body),
                    HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
        })
    }

    /// "Let Harbor act for me", on, with one thing added today and three older ones (only
    /// the three latest show).
    static func fixtureActing(now: Date) -> ActForMe? {
        // Typed one piece at a time: as one literal it took CI's compiler too long.
        let t: Double = now.timeIntervalSince1970
        let does: [String] = [
            "Adds an event or deadline you missed in a text from a saved contact to Calendar or Reminders.",
            "Holds a free hour on your Day plan for work due today or in the next three days."]
        let short: [String] = ["Adds events and deadlines from your contacts' iMessages",
                               "Holds time on your Day for work due soon"]
        func done(_ title: String, _ who: String, hoursAgo: Double) -> [String: Any] {
            ["title": title, "who": who, "at": t - hoursAgo * 3600]
        }
        let recent: [[String: Any]] = [
            done("CS 101 lab moved to Tue 2 PM", "Prof. Alvarez", hoursAgo: 3),
            done("Held 3–4 PM for Worksheet 3 for QNT 210", "", hoursAgo: 20),
            done("Held 9–9:30 AM for Week 8 Reading for CS 101", "", hoursAgo: 40),
            done("Invented older action that should not show", "", hoursAgo: 70)]
        var json: [String: Any] = ["enabled": true, "asked": true, "today": 1]
        json["does"] = does
        json["does_short"] = short
        json["recent"] = recent
        return ActForMe(json)
    }

    /// A demo day: Hack Day and Hacktoberfest at midday, a QNT 210 worksheet to
    /// block time for, Dana's exam email, "Jo: let's talk tmrw", a recruiter's
    /// coffee chat and a Trader Joe's reminder; three cards, seven to-dos and
    /// six thread summaries (one from a linked judge account).
    static func fixtureProactive(dayStart: Double, working: Bool, manyEmails: Bool = false,
                                 danaToday: Bool = false, emailsStress: Bool = false,
                                 emailsWhenever: Bool = false, lonePage: Bool = false) -> [String: Any] {
        func at(_ h: Double) -> Double { dayStart + h * 3600 }
        let me = "me"
        let manyRows: Bool = manyEmails || emailsStress
        var cards: [[String: Any]] = [
            ["id": "card-stat", "meta": "Due tomorrow · Reminders", "account": me,
             "title": "Worksheet 3 for QNT 210",
             "body": "You're free 2–3 PM after Hack Day. I'll hold that hour.",
             "why": "It's due tomorrow at 11:59 PM and nothing on your day covers it.",
             "sources": [["kind": "reminders", "ref": "rem:stat7", "who": "", "quote": "QNT 210 worksheet 3"]],
             "action": ["method": "block_time", "button": "", "draft": "", "recipient": "",
                        "slot": ["start": at(14), "end": at(15)], "event": NSNull(), "envelope": "opaque"]],
            ["id": "card-ed", "meta": "Waiting 1 day · Mail", "account": me,
             "title": "Reply to Dana's exam email",
             "body": "Dana asked if you can take Exam 1 early on Tuesday. You're free 9–11 AM, so I've drafted a yes.",
             "why": "Dana asked yesterday and you haven't replied.",
             "sources": [["kind": "mail", "ref": "mail:ed-1", "who": "Dana Okafor",
                          "quote": "Would you be able to take Exam 1 early, Tuesday morning?"]],
             // Dana's thread's own message: the Brief shows this reply as the card only.
             "reply_ref": ["message_id": "<dana-1@example.edu>", "account": me, "account_id": "acct-1"],
             "action": ["method": "email_reply", "button": "Send the yes?",
                        "recipient": "Dana Okafor <dana.okafor@example.edu>",
                        "draft": "Hi Dana,\n\nYes, Tuesday morning works. I can come in at 9. Thanks for setting it up.\n\nBest,\nAlex",
                        "event": NSNull(), "envelope": "opaque"]],
            ["id": "card-exam", "meta": "Wednesday · Mail", "account": me,
             "title": "Remind me: Exam 1 Wed",
             "body": "Dana's email puts Exam 1 on Wednesday at 10 AM in Room 321. I'll remind you Tuesday at 7 PM to review.",
             "why": "An exam date in your mail isn't on your calendar or reminders.",
             "sources": [["kind": "mail", "ref": "mail:ed-1", "who": "Dana Okafor", "quote": "Exam 1 is Wednesday at 10 in Room 321"]],
             "action": ["method": "reminder", "button": "Set the reminder?", "draft": "", "recipient": "",
                        "event": NSNull(), "envelope": "opaque"]],
            // What Harbor added by itself today (acting for you), with its Undo.
            ["id": "card-added", "meta": "Today · Messages", "account": me,
             "title": "CS 101 lab moved to Tue 2 PM", "when": "from Prof. Alvarez",
             "body": "Prof. Alvarez texted that the lab moved, so Harbor put it on your calendar.",
             "why": "A saved contact's text moved an event; you said Harbor may add those.",
             "sources": [["kind": "messages", "ref": "msg:alvarez-1", "who": "Prof. Alvarez", "quote": "Lab moves to Tuesday at 2"]],
             "action": ["method": "undo_add", "button": "", "draft": "", "recipient": "",
                        "event": NSNull(), "envelope": "opaque"]],
        ]
        func todo(_ id: String, _ title: String, _ source: String, who: String = "", quote: String = "",
                  due: Double?, label: String, kind: String = "task", card: String? = nil, account: String = "me") -> [String: Any] {
            ["id": id, "title": title, "source": source, "account": account, "who": who, "quote": quote,
             "due_ts": due.map { at($0) } ?? NSNull(), "due_label": label, "kind": kind, "done": false,
             "card_id": card ?? NSNull(),
             // Clear (and Mark done for a dated reminder) behind the Brief's row icons.
             "fingerprint": "fp-" + id, "can_complete": source == "reminders" && due != nil]
        }
        var todos: [[String: Any]] = [
            todo("todo-read-cse", "Readings", "reminders", who: "CMP 140", due: 17, label: "5 PM"),
            todo("todo-read-stat", "Readings", "reminders", who: "QNT 210", due: 24 + 12, label: "Tomorrow"),
            todo("todo-stat", "Worksheet 3", "reminders", who: "QNT 210", due: 24 + 23.98, label: "Tomorrow", card: "card-stat"),
            todo("todo-jo", "Call Jo", "messages", who: "Jo Tanaka", quote: "let's talk tmrw", due: 24, label: "Tomorrow", kind: "call"),
            todo("todo-tj", "Go to Trader Joe's", "reminders", due: 17.5, label: "5:30 PM", kind: "errand"),
            todo("todo-sam", "Coffee chat with Sam", "mail", who: "Sam Rivera, recruiter",
                 quote: "30-minute coffee chat next week?", due: nil, label: "This week"),
            todo("todo-hack", "Hack Day", "calendar", due: 11.75, label: "11:45 AM", kind: "event"),
            // Later in the week, so they show only once the list is opened
            // (brief-todos): a text in an unnamed group as the service labels
            // it, a quote that repeats its title, a course code in brackets.
            todo("todo-group", "Pick a time for the study group", "messages", who: "Lee Park in of 3 (Dana, Lee Park, Sam)",
                 quote: "can everyone do Sunday?", due: 24 * 3 + 19, label: "Tue"),
            todo("todo-writeup", "Finish the lab writeup", "mail", who: "Dana Okafor", quote: "finish the lab writeup!",
                 due: 24 * 3 + 20, label: "Tue"),
            todo("todo-cs-reading", "Chapter 4 reading [CS 101]", "reminders", due: 24 * 3 + 21, label: "Tue"),
        ]
        var threadRows: [[String: Any]] = [
            ["id": "t-ed", "source": "mail", "account": me, "who": "Dana", "title": "Exam 1 timing",
             "summary": "Asks if you can take Exam 1 early on Tuesday morning; the exam itself is Wednesday at 10.",
             "needs_reply": true, "received_ts": danaToday ? at(8) : at(-14),
             "reply_ref": ["message_id": "<dana-1@example.edu>", "account": me, "account_id": "acct-1"]],
            ["id": "t-jo", "source": "messages", "account": me, "who": "Jo Tanaka", "title": "",
             "summary": "Wants to talk tomorrow; nothing urgent, just catching up.",
             "needs_reply": true, "received_ts": at(-15), "reply_ref": [String: String]()],
            ["id": "t-sam", "source": "mail", "account": me, "who": "Sam Rivera", "title": "Coffee chat next week?",
             "summary": "A recruiter confirmed your 30-minute coffee chat for Thursday at 3; a calendar invite is coming.",
             // The service's one-line gist for the Emails board (invented); the other threads have none.
             "gist": "Coffee chat confirmed for Thursday at 3; an invite is on its way.",
             "needs_reply": false, "received_ts": at(-36),
             "reply_ref": ["message_id": "<sam-1@example.com>", "account": me, "account_id": "acct-1"]],
            ["id": "t-lee-park", "source": "messages", "account": me, "who": "Lee Park", "title": "",
             "summary": "Sent the club pitch deck; says no rush on feedback.",
             "needs_reply": false, "received_ts": at(9.8), "reply_ref": [String: String]()],
            ["id": "t-lee", "source": "mail", "account": me, "who": "Prof. Lee", "title": "Thesis meeting moved",
             "summary": "Moved your thesis meeting to Tuesday at 2 PM.",
             "needs_reply": false, "received_ts": at(8.5),
             "reply_ref": ["message_id": "<thesis-4@example.edu>", "account": me, "account_id": "acct-1"]],
            ["id": "t-hack", "source": "mail", "account": judgeAccount, "who": "Hackathon Team", "title": "Judging schedule",
             "summary": "Judging starts at noon in Hall B; each demo gets five minutes plus questions.",
             "gist": "Judging starts at noon in Hall B, five minutes per demo.",
             "needs_reply": false, "received_ts": at(8),
             "reply_ref": ["message_id": "<hack-1@gmail.com>", "account": judgeAccount]],
        ]
        // Invented extra mail for the "-many" scenes: four that need a reply (Act now),
        // four from today (This week) and four older ones (Whenever).
        func extra(_ id: String, _ who: String, _ title: String, reply: Bool, hoursAgo: Double) -> [String: Any] {
            ["id": id, "source": "mail", "account": me, "who": who, "title": title,
             "summary": emailsStress
                ? "An invented email for the board's scroll, written long on purpose so its gist runs past the row's edge and is cut there."
                : "An invented email for the board's scroll.", "needs_reply": reply, "received_ts": at(10.4 - hoursAgo),
             "reply_ref": ["message_id": "<\(id)@example.com>", "account": me, "account_id": "acct-1"]]
        }
        // Some as the service writes them: a gist of its own, a summary opening
        // with the sender ("<who> emailed: …", dropped on the row), one with a
        // hole in it (the row shows the subject instead).
        func shaped(_ row: [String: Any], summary: String? = nil, gist: String? = nil) -> [String: Any] {
            var row = row
            if let summary { row["summary"] = summary }
            if let gist { row["gist"] = gist }
            return row
        }
        let extraRows: [[String: Any]] = manyRows ? [
            shaped(extra("t-x1", "Riley Chen", "Lab partner swap for next week", reply: true, hoursAgo: 3),
                   gist: "Wants to swap lab partners before Monday's session."),
            extra("t-x2", "Morgan Diaz", "Can you cover my Thursday shift?", reply: true, hoursAgo: 5),
            extra("t-x3", "Club Board", "Vote on the spring budget by Friday", reply: true, hoursAgo: 20),
            extra("t-x4", "Avery Brooks", "Notes from today's section", reply: false, hoursAgo: 1),
            shaped(extra("t-x5", "Library", "Your hold is ready for pickup", reply: false, hoursAgo: 2),
                   summary: "Library emailed: Your hold is ready for pickup."),
            shaped(extra("t-x6", "Campus Rec", "Intramural schedule posted", reply: false, hoursAgo: 6),
                   summary: "Note: the … for the spring season is now posted online."),
            extra("t-x7", "Housing Office", "Winter break move-out checklist", reply: false, hoursAgo: 72),
            extra("t-x8", "Career Center", "Resume review drop-in hours", reply: false, hoursAgo: 96),
            extra("t-x9", "Dining Services", "New hours over the holidays", reply: false, hoursAgo: 120),
            extra("t-x10", "Alumni Office", "Mentor program sign-ups open", reply: false, hoursAgo: 150),
        ] : []
        if emailsStress {
            // Dana's email at its longest: a ~120-character subject, a long summary, a long
            // sender and address, and a long drafted reply (all invented).
            threadRows[0]["title"] = "Exam 1 timing, the room change for Wednesday, and whether the early sitting on Tuesday morning still works for you"
            threadRows[0]["who"] = "Dana Okafor-Whitfield"
            threadRows[0]["summary"] = "Asks if you can take Exam 1 early on Tuesday morning instead of Wednesday, because the room "
                + "was double-booked. She needs an answer by tonight so she can tell the testing office, and says the early sitting "
                + "would be in Room 118 with the same time limit and the same calculator rules as everyone else."
            cards[1]["title"] = "Reply to Dana's exam email about the early sitting"
            cards[1]["sources"] = [["kind": "mail", "ref": "mail:ed-1", "who": "Dana Okafor-Whitfield",
                                    "quote": "Would you be able to take Exam 1 early, Tuesday morning?"]]
            cards[1]["action"] = ["method": "email_reply", "button": "Send the yes?",
                                  "recipient": "Dana Okafor-Whitfield <dana.okafor-whitfield.testing-office@department.example.edu>",
                                  "draft": "Hi Dana,\n\nYes, Tuesday morning works for me. I can be in Room 118 by 8:45 so we start "
                                      + "on time at 9, and I'll bring my own calculator. Thank you for sorting out the room and "
                                      + "letting me know so early; please tell the testing office I'm confirmed.\n\nBest,\nAlex",
                                  "event": NSNull(), "envelope": "opaque"]
        }
        if emailsWhenever {
            // Only older emails to read: no drafted reply, nothing that needs an answer, nothing fresh.
            cards.removeAll { ($0["action"] as? [String: Any])?["method"] as? String == "email_reply" }
            todos.removeAll { $0["source"] as? String == "mail" }
            threadRows = threadRows.map { row in
                var row = row
                if row["source"] as? String == "mail" { row["needs_reply"] = false; row["received_ts"] = at(-24 * 4) }
                return row
            }
        }
        // Each thread's Clear needs its fingerprint, as the service sends it.
        let threads: [[String: Any]] = (threadRows + extraRows).map { row in
            var row = row
            row["fingerprint"] = "fp-" + (row["id"] as? String ?? "")
            return row
        }
        return [
            "state": working ? "working" : "ready", "as_of": at(10.4), "progress": ["done": 12, "total": 40],
            "accounts": [me, judgeAccount], "owner": ["id": "me", "label": "Alex"],
            "lede": "Hack Day fills your midday, and Worksheet 3 is the one thing to get ahead of.",
            "summary": "Hack Day runs 11:45 to 2 with Hacktoberfest at noon. Worksheet 3 for QNT 210 is due tomorrow, Dana is waiting on an exam reply, and Jo wants to talk tomorrow.",
            "stats": ["read": 49, "found": 3, "drafted": 1, "as_of": at(10.4)],
            "cards": working ? Array(cards.prefix(1))
                : lonePage ? cards.filter { ["card-ed", "card-added"].contains($0["id"] as? String ?? "") } : cards,
            "todos": lonePage ? [] : todos,
            "threads": lonePage ? threads.filter { ($0["id"] as? String) == "t-ed" } : threads,
        ]
    }

    /// Without `proactive` (the default) this is the Brief from before the
    /// proactive engine, which tests/BriefTimeViewChecks.swift exercises.
    /// With `study` the day also carries the Study tab's blocks, school
    /// deadlines and SCHOOL summary (the "-study" scenes); without it the plan
    /// is exactly what it was before Study.
    static func fixturePlan(day: String, dayStart: Double, proactive: ProactiveFixture = .none,
                            study withStudy: Bool = false, calendarFacts: Bool = false,
                            noCalendar: Bool = false) throws -> Data {
        func at(_ h: Double) -> Double { dayStart + h * 3600 }
        func block(_ id: String, _ title: String, _ start: Double, _ end: Double, _ kind: String,
                   task: String? = nil, pattern: String? = nil, evidence: String? = nil) -> [String: Any] {
            var b: [String: Any] = ["id": id, "title": title, "start": at(start), "end": at(end), "kind": kind, "warnings": []]
            if let task { b["task_id"] = task }
            if let pattern { b["pattern_id"] = pattern }
            if let evidence { b["evidence_id"] = evidence }
            return b
        }
        func need(_ id: String, _ source: String, _ title: String, due: Double?, extra: [String: Any] = [:]) -> [String: Any] {
            ["id": id, "source": source, "title": title, "reason": "", "quote": "", "due_ts": due.map { at($0) } ?? NSNull(),
             "priority": 1, "reference": source + ":" + id, "suggested_minutes": 25, "needs_review": source != "reminders"]
                .merging(extra) { $1 }
        }
        var blocks = proactive == .none ? [
            block("lunch", "Lunch with Sam", 11.5, 12.5, "calendar"),
            block("lecture", "CMP 140 lecture", 14, 15.25, "calendar"),
            block("club", "Startup club meeting", 18, 19, "calendar"),
            block("pa2-a", "Work on PA 2", 20, 21.5, "suggestion", evidence: "pa2"),
        ] : [
            block("hackday", "Hack Day", 11.75, 14, "calendar"),
            block("hacktober", "Hacktoberfest", 12, 13, "calendar"),
            block("club", "Startup club meeting", 18, 19, "calendar"),
            block("pa2-a", "Work on PA 2", 20, 21.5, "suggestion", evidence: "pa2"),
        ]
        if calendarFacts {
            // What the service adds to a synced Calendar event (checkin.annotate_calendar_blocks):
            // the user's own events on a writable calendar, so the ⋯ menu offers Move.
            blocks = blocks.map { block in
                guard block["kind"] as? String == "calendar" else { return block }
                return block.merging(["source_id": "qa-cal-\(block["id"] ?? "")", "all_day": false, "invitee_count": 0,
                                      "organizer_is_user": true, "calendar_writable": true,
                                      "cancel_blocked": "", "move_blocked": ""]) { $1 }
            }
        }
        // Calendar access off: no Calendar events or all-day items reach the plan.
        if noCalendar { blocks = blocks.filter { $0["kind"] as? String != "calendar" } }
        var workspace: [String: Any] = [
            "attention": [
                need("pa2", "reminders", "PA 2", due: 23.98),
                need("doordash", "reminders", "Get DoorDash order", due: -20),
                need("junk", "reminders", "nothing", due: 12),
                need("jo", "messages", "Jo: are we still on for dinner at 7?", due: nil,
                     extra: ["sender": "Jo", "received_ts": at(12.6)]),
                need("jo-2", "messages", "Jo: lmk!", due: nil, extra: ["sender": "Jo", "received_ts": at(12.9)]),
                need("mom", "messages", "Mom: call me when you can", due: nil, extra: ["sender": "Mom", "received_ts": at(9.2)]),
                need("sam", "messages", "Sam: thanks!", due: nil,
                     extra: ["sender": "Sam", "received_ts": at(10), "replied": true]),
                need("club", "calendar", "NSU startup club, E2-506", due: 24 * 4 + 18),
                need("essay", "reminders", "Essay outline", due: 24 * 4 + 18),
                need("draft", "email", "Can you review my draft?", due: nil,
                     extra: ["sender": "Jordan Kim", "person": true, "received_ts": at(11)]),
                need("thesis", "email", "Thesis meeting", due: nil,
                     extra: ["sender": "Prof. Lee", "person": true, "received_ts": at(12.2)]),
                need("office-1", "email", "Riverton Community Office Hours", due: nil,
                     extra: ["sender": "John Quill <john@example.edu>", "person": true, "received_ts": at(10.5)]),
                need("office-2", "email", "Canceled: Riverton Community Office Hours", due: nil,
                     extra: ["sender": "John Quill <john@example.edu>", "person": true, "received_ts": at(10.4)]),
                need("private", "email", "Private details omitted.", due: nil,
                     extra: ["sender": "Bank", "person": false, "received_ts": at(9)]),
                need("techweek", "email", "Tech Week starts today", due: nil,
                     extra: ["sender": "NSU Events", "person": false, "received_ts": at(8)]),
                need("subscribed", "email", "You're subscribed: The Download", due: nil,
                     extra: ["sender": "MIT Technology Review", "person": false, "received_ts": at(7)]),
            ],
            "attention_omitted": 0,
            "needs_you": ["items": [
                ["id": "doordash", "kind": "overdue", "text": "Get DoorDash order", "due_ts": at(-20), "all_day": false],
                ["id": "pa2", "kind": "due", "text": "PA 2", "due_ts": at(23.98), "all_day": false],
                ["id": "thesis", "kind": "mail", "text": "“Thesis meeting” from Prof. Lee", "due_ts": NSNull(), "all_day": false],
                ["id": "draft", "kind": "mail", "text": "“Can you review my draft?” from Jordan Kim", "due_ts": NSNull(), "all_day": false],
            ], "more": 4],
            "source_coverage": [["source": "email", "ready": true, "detail": "5 unread", "inspected": 5, "omitted": 0],
                                ["source": "messages", "ready": true, "detail": "", "inspected": 3, "omitted": 0]],
            "behavior_detail": "Tentative", "explanation": "",
            "mail_overview": ["text": "Mostly delivery updates and newsletters", "source": "model"],
            "texts_overview": ["text": "Mostly dinner plans and family check-ins", "source": "model"],
            "mail_summary": ["text": "Prof. Lee moved your thesis meeting to Tuesday and Jordan Kim wants feedback on an essay draft by Monday. John Quill canceled Riverton Community Office Hours. The rest is Tech Week promos and newsletters.", "source": "model"],
            "proposed_plan": ["blocks": blocks, "unscheduled": [["task_id": "t-essay", "title": "Essay outline",
                                                                "reason": "Needs 45 min; the largest gap is 30 min"]],
                              "warnings": ["Reminders are not current; some deadlines may be missing."]],
        ]
        if proactive != .none {
            workspace["proactive"] = fixtureProactive(dayStart: dayStart, working: proactive == .working,
                                                      manyEmails: proactive == .manyEmails,
                                                      danaToday: proactive == .danaToday,
                                                      emailsStress: proactive == .emailsStress,
                                                      emailsWhenever: proactive == .emailsWhenever,
                                                      lonePage: proactive == .lonePage)
        }
        // Study (service/study/day_hook.py): two study blocks before what they're
        // for, both deadlines, and the summary behind the Brief's SCHOOL line.
        let night = 23 + 59.0 / 60
        // Lab 5's block and deadline name the slides that cover it, and the
        // deadline offers a 15-minute review of them.
        let listSlides: [[String: Any]] = [["source_id": "qa-deck-6", "deck": "Lecture 6: Lists", "pages": [2, 3, 4, 5, 6]]]
        var lab5Block = block("study-block:qa:lab5", "Study: Lab 5: Lists", 16.5, 17.25, "study")
        lab5Block["slides"] = listSlides
        lab5Block["covers_text"] = "Slides 2–6 of Lecture 6 cover it."
        // "Add to calendar": the service sets `added` on each study block. Lab 5's
        // is already on the calendar (Undo); Problem set 6 offers the add.
        lab5Block["added"] = true
        lab5Block["event_source_id"] = "qa-cal-event-lab5"
        var pset6Block = block("study-block:qa:pset6", "Study: Problem set 6", 15.5, 16.25, "study")
        pset6Block["added"] = false
        pset6Block["event_source_id"] = NSNull()
        let studyBlocks = [pset6Block, lab5Block]
        let studyDeadlines: [[String: Any]] = [
            ["id": "study:qa:pset6", "title": "Problem set 6 · MATH 110", "due_ts": at(17), "source": "study"],
            ["id": "study:qa:lab5", "title": "Lab 5: Lists · CS 101", "due_ts": at(night), "source": "study",
             "slides": listSlides, "covers_text": "Slides 2–6 of Lecture 6 cover it.",
             "review": ["minutes": 15, "pages": [2, 3, 4, 5, 6].map { ["source_id": "qa-deck-6", "page": $0] }]],
        ]
        let study: [String: Any] = [
            "due_today": [
                ["id": "qa:pset6", "title": "Problem set 6", "course_name": "MATH 110", "due_ts": at(17),
                 "all_day": false, "kind": "assignment", "status": "upcoming"],
                ["id": "qa:lab5", "title": "Lab 5: Lists", "course_name": "CS 101", "due_ts": at(night),
                 "all_day": false, "kind": "assignment", "status": "upcoming"],
            ],
            "due_tomorrow_count": 2, "due_week_count": 6, "missing_count": 1,
            "next_test": ["id": "qa:quiz3", "title": "Quiz 3: Loops", "course_name": "CS 101", "due_ts": at(24 + 10)],
            "line": "2 due today: Problem set 6 (MATH 110), Lab 5: Lists (CS 101)", "sample": false,
            // This week's open work, soonest first (today's two among it): the
            // Brief lists three, Day lists what isn't due today. One course has
            // no short label, so its row names the course.
            "upcoming": [
                ["id": "qa:pset6", "title": "Problem set 6", "course_name": "MATH 110", "course_label": "MATH 110",
                 "due_ts": at(17), "all_day": false, "kind": "assignment", "status": "upcoming",
                 "url": "https://canvas.example.edu/courses/110/assignments/6006", "url_kind": "assignment"],
                ["id": "qa:lab5", "title": "Lab 5: Lists", "course_name": "CS 101", "course_label": "CS 101",
                 "due_ts": at(night), "all_day": false, "kind": "assignment", "status": "upcoming"],
                ["id": "qa:quiz3", "title": "Quiz 3: Loops", "course_name": "CS 101", "course_label": "CS 101",
                 "due_ts": at(24 + 10), "all_day": false, "kind": "quiz", "status": "upcoming"],
                ["id": "qa:reading4", "title": "Reading response 4: Ways of seeing", "course_name": "Writing and Rhetoric: Voices and Global Perspectives",
                 "course_label": "", "due_ts": at(24 + night), "all_day": false, "kind": "reading", "status": "upcoming"],
                ["id": "qa:pset7", "title": "Problem set 7", "course_name": "MATH 110", "course_label": "MATH 110",
                 "due_ts": at(24 * 3), "all_day": true, "kind": "assignment", "status": "upcoming"],
                ["id": "qa:proposal", "title": "Project proposal", "course_name": "CS 101", "course_label": "CS 101",
                 "due_ts": at(24 * 5 + 12), "all_day": false, "kind": "project", "status": "upcoming"],
            ],
            "upcoming_more": 1,
            // Due today and tomorrow, first in READY FOR YOU: one with its guide and its page,
            // one with only the course's guide and no page, one with a page and nothing made yet.
            "due_soon": [
                ["id": "qa:pset6", "title": "Problem set 6", "course_name": "MATH 110", "course_label": "MATH 110",
                 "due_ts": at(17), "all_day": false, "kind": "assignment", "status": "upcoming", "day": "today",
                 "url": "https://canvas.example.edu/courses/110/assignments/6006", "url_kind": "assignment",
                 "material": ["id": "m-guide-pset6", "kind": "guide", "scope": "assignment",
                              "title": "Problem set 6 guide"]],
                ["id": "qa:lab5", "title": "Lab 5: Lists", "course_name": "CS 101", "course_label": "CS 101",
                 "due_ts": at(night), "all_day": false, "kind": "assignment", "status": "upcoming", "day": "today",
                 "url": NSNull(), "url_kind": NSNull(),
                 "material": ["id": "m-guide-cs101", "kind": "guide", "scope": "course", "title": "CS 101 guide"]],
                ["id": "qa:reading4", "title": "Reading response 4: Ways of seeing",
                 "course_name": "Writing and Rhetoric: Voices and Global Perspectives", "course_label": "",
                 "due_ts": at(24 + night), "all_day": false, "kind": "reading", "status": "upcoming",
                 "day": "tomorrow", "url": "https://canvas.example.edu/courses/77/assignments/7004",
                 "url_kind": "assignment", "material": NSNull()],
            ],
            "due_soon_more": 0,
            // What Study got ready: a quiz it made, and an assignment's slides
            // (three decks, so the line says "+1"); then two weak topics.
            "ready": [
                ["id": "ready:qa:quiz3", "kind": "quiz", "assignment_id": "qa:quiz3", "course": "CS 101",
                 "title": "Quiz 3: Loops", "due_ts": at(24 + 10),
                 "text": "CS 101 quiz tomorrow. I made a 10-question quiz from weeks 5 and 6.", "material_id": "m-quiz",
                 "slides": [["source_id": "qa-deck-5", "deck": "Week 5: Loops", "pages": [2, 3, 4, 5]],
                            ["source_id": "qa-deck-w6", "deck": "Week 6: While loops", "pages": [1, 2, 6]]]],
                ["id": "ready:qa:pa3", "kind": "assignment", "assignment_id": "qa:pa3", "course": "CS 101",
                 "title": "PA 3", "due_ts": at(24 * 4 + 23),
                 "text": "PA 3 is due Friday. Lectures 7 and 8 cover it.", "material_id": NSNull(),
                 "slides": [["source_id": "qa-deck-7", "deck": "Lecture 7: Pointers", "pages": [4, 5, 6, 7, 8, 9]],
                            ["source_id": "qa-deck-8", "deck": "Lecture 8: Arrays", "pages": [2, 5, 7]],
                            ["source_id": "qa-deck-9", "deck": "Lecture 9: Strings", "pages": [1]]]],
            ],
            "weak": [
                ["id": "weak:qa:pointers", "course": "CS 101", "topic": "Pointers", "count": 3,
                 "text": "You missed 3 on pointers; here are those two slides again.",
                 "slides": [["source_id": "qa-deck-7", "deck": "Lecture 7: Pointers", "pages": [6, 8]]]],
                ["id": "weak:qa:limits", "course": "MATH 110", "topic": "Limits", "count": 2,
                 "text": "You missed 2 on limits.", "slides": []],
            ],
        ]
        var payload: [String: Any] = [
            "day": day, "timezone": zone.identifier, "generated_at": at(13.1), "revision": 3, "provisional": false,
            "warnings": [], "tasks": [], "blocks": [], "deadlines": [],
            "all_day": [["id": "allday", "title": "PA 2 [CMP-140-04]", "start": at(0), "kind": "calendar", "warnings": []]],
            "unscheduled": [],
            "sources": ["calendar": ["ready": true, "last_sync": at(13), "reason": "Up to date"]],
            "preferences": ["start_minute": 540, "end_minute": 1320, "not_before": NSNull()],
            "workspace": workspace,
        ]
        if noCalendar {
            payload["all_day"] = [[String: Any]]()
            payload["sources"] = ["calendar": ["ready": false, "last_sync": NSNull(), "state": "unavailable",
                                               "blocked": "calendar_access",
                                               "reason": "Calendar access is off for Harbor."]]
            workspace["attention"] = (workspace["attention"] as? [[String: Any]] ?? []).filter { $0["source"] as? String != "calendar" }
            payload["workspace"] = workspace
        }
        if withStudy {
            payload["blocks"] = studyBlocks
            payload["deadlines"] = studyDeadlines
            payload["study"] = study
        }
        return try JSONSerialization.data(withJSONObject: payload)
    }

    /// The week route's stub (`GET /assistant/today/week`), in its exact
    /// shape. Today's entry is what the shown day's own plan counts at 10:32
    /// (six on the clock, four due), so the two agree; then a busy day, a free
    /// day, a day whose calendar wasn't current, and three ordinary days.
    static func fixtureWeek(start: String, today: Date) throws -> Data {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let parts = start.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3,
              let first = calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2], hour: 12)) else {
            throw URLError(.badURL)
        }
        let dates = (0..<7).compactMap { calendar.date(byAdding: .day, value: $0, to: first) }
        let keys = DayWeek.keys(dates, calendar: calendar)
        let todayKey = DayWeek.keys([today], calendar: calendar)[0]
        func ready(_ key: String, _ spans: [[Any]], due: Int) -> [String: Any] {
            let minutes = spans.reduce(0) { $0 + (($1[1] as? Int ?? 0) - ($1[0] as? Int ?? 0)) }
            return ["day": key, "calendar_ready": true, "on_clock": spans.count, "on_clock_minutes": minutes,
                    "due": due, "all_day": 0, "spans": spans]
        }
        // Today: Hack Day, Hacktoberfest, two study blocks, the club meeting and
        // the dinner caught in texts (as the shown day counts it), and the plan's suggestion.
        let todaySpans: [[Any]] = [[705, 840, "calendar"], [720, 780, "calendar"], [930, 975, "study"],
                                   [990, 1035, "study"], [1080, 1140, "calendar"], [1140, 1200, "caught"],
                                   [1200, 1290, "suggestion"]]
        let busy: [[Any]] = [[540, 600, "calendar"], [600, 690, "calendar"], [780, 870, "calendar"],
                             [900, 1020, "study"], [1080, 1170, "calendar"]]
        let ordinary: [[Any]] = [[600, 675, "calendar"], [840, 900, "calendar"]]
        var others = keys.filter { $0 != todayKey }.makeIterator()
        let busyKey = others.next(), freeKey = others.next(), notReadyKey = others.next()
        let days: [[String: Any]] = keys.map { key in
            switch key {
            case todayKey:
                return ready(key, todaySpans, due: 4)
            case busyKey: return ready(key, busy, due: 2)
            case freeKey: return ready(key, [], due: 0)
            case notReadyKey: return ["day": key, "calendar_ready": false]
            default: return ready(key, ordinary, due: 1)
            }
        }
        return try JSONSerialization.data(withJSONObject: ["start": start, "timezone": zone.identifier, "days": days])
    }

    static func fixtureUpcoming(dayStart: Double) throws -> Data {
        func at(_ h: Double) -> Double { dayStart + h * 3600 }
        let rows: [[String: Any]] = [
            ["id": "u1", "title": "Work on PA 2", "when_ts": at(14), "source": "calendar", "kind": "event"],
            ["id": "u2", "title": "Essay outline", "when_ts": at(24 * 4 + 18), "source": "reminders", "kind": "reminder"],
            ["id": "u3", "title": "NSU startup club, E2-506", "when_ts": at(24 * 4 + 18), "source": "calendar", "kind": "event"],
            ["id": "u4", "title": "CMP 140 midterm", "when_ts": at(24 * 6 + 10), "source": "calendar", "kind": "exam"],
        ]
        return try JSONSerialization.data(withJSONObject: ["commitments": rows])
    }

    static let fixtureBrief = """
    Good afternoon — Saturday, October 17. ☀️

    **🧭 Keeping in mind**
    - PA 2 is due tonight, and you said finishing CMP 140 strong matters this quarter.

    **📅 Today**
    - All day – PA 2 [CMP-140-04]

    **📧 Inbox — 12 emails · 5 unread**
    **Worth a look**
    - Advisor: Thesis meeting moved to Tuesday
    - Tech Week: starts today

    **💬 Messages**
    - **Jo** · 2 messages, latest 12:54 PM — Jo: “lmk!”
    - **Mom** · 1 message, latest 9:12 AM — “call me when you can”
    - **Sam** · 2 messages, latest 10:00 AM — Me: “np”

    Let me know if you'd like me to dig into any of these or draft a reply.
    """

    static func fixtureAttention(dayStart: Double) throws -> Data {
        let payload: [String: Any] = [
            "settings": ["mode": "shadow", "daily_cap": 3], "created_today": 0,
            "recent": [["source_id": "msg-1", "state": "shadow", "title": "Dinner with Jo?",
                        "event_ts": dayStart + 19 * 3600, "decided_at": dayStart + 12 * 3600, "when": "7 PM",
                        "quote": "dinner at 7?", "undoable": false]],
        ]
        return try JSONSerialization.data(withJSONObject: payload)
    }
}

// MARK: - Study (docs/STUDY_TAB.md)

/// The Study tab against synthetic coursework: four courses, eight assignments
/// spread over Missing, Today, Tomorrow and This week (by this Mac's clock, as
/// the tab groups them), four saved materials about Python lists and loops, and
/// one full material of each kind. Each scene has its own StudyModel whose
/// transport answers here; nothing reaches the service, a browser or a key.
extension NotchQADriver {
    static func studyScenes(model: OverlayModel) -> [(name: String, tab: NotchTab, view: () -> AnyView)] {
        let midnight = Calendar.current.startOfDay(for: Date()).timeIntervalSince1970
        let state = studyState(midnight: midnight)
        let empty: [String: Any] = [
            "connector": studyConnector(ready: false), "sample": false, "last_import": NSNull(),
            "courses": [], "assignments": [], "materials": [],
        ]
        // The panel on a 14" MacBook Pro's default screen: a header-sized band, then
        // the tab capped at half the screen (SurfaceLayout.studyContentCap).
        let header: CGFloat = 30
        let side: CGFloat = (1512 - 185) / 2
        let layout = SurfaceLayout.make(for: DisplayMetrics(
            frame: CGRect(x: 0, y: 0, width: 1512, height: 982),
            visibleFrame: CGRect(x: 0, y: 0, width: 1512, height: 950),
            safeAreaTop: 32, auxLeftWidth: side, auxRightWidth: side, isBuiltIn: true))
        func scene(_ name: String, state: [String: Any], opened: String? = nil, deck: Bool = false,
                   connector: Bool = false) -> (name: String, tab: NotchTab, view: () -> AnyView) {
            (name, .study, {
                let base = studyTransport(state: state, midnight: midnight)
                // The deck scene also answers the pages and settings routes, so a
                // refresh in the view keeps the same deck and toggle.
                let transport: StudyModel.Transport = deck ? { request in
                    let path = request.url?.path ?? ""
                    func reply(_ object: Any) throws -> (Data, URLResponse) {
                        (try JSONSerialization.data(withJSONObject: object),
                         HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!)
                    }
                    if path.hasSuffix("/pages") { return try reply(["pages": studyDeckPages()]) }
                    if path == "/study/settings" { return try reply(["auto_prepare": true]) }
                    return try await base(request)
                } : base
                let study = StudyModel(transport: transport, reader: { [] })
                let decoded = try? JSONDecoder().decode(StudyState.self, from: JSONSerialization.data(withJSONObject: state))
                let material = opened.flatMap { id in
                    (try? JSONSerialization.data(withJSONObject: studyMaterial(id, midnight: midnight)))
                        .flatMap { try? JSONDecoder().decode(StudyMaterial.self, from: $0) }
                }
                precondition(decoded != nil && (opened == nil || material != nil), "\(name): the Study fixture must decode")
                study.show(state: decoded, opened: material)
                study.showingConnector = connector
                if deck, let source = decoded?.sources.first(where: { $0.id == "src-7" }) {
                    let pages = (try? JSONSerialization.data(withJSONObject: ["pages": studyDeckPages()]))
                        .flatMap { try? JSONDecoder().decode(StudyDeckPages.self, from: $0) }?.pages ?? []
                    precondition(pages.count == 12, "\(name): the deck fixture must decode")
                    study.show(deck: StudyOpenDeck(source: source, pages: pages, loading: false), autoPrepare: true)
                }
                return AnyView(VStack(alignment: .leading, spacing: 0) {
                    Text("HEADER (fixed) · 1512×982 pt · Study panel ≤ \(Int(layout.maxStudyPanelHeight))")
                        .font(.harbor(size: 11, design: .monospaced)).foregroundStyle(Theme.textMuted)
                        .frame(maxWidth: .infinity, minHeight: header, maxHeight: header, alignment: .leading)
                    NotchStudyView(model: model, study: study, cap: layout.studyContentCap(headerHeight: header))
                        .padding(.top, SurfaceLayout.tabTopPadding)
                }
                // The driver pads every scene 18 pt; the panel's top inset is the notch's.
                .padding(.top, layout.contentTopInset - 18))
            })
        }
        return [
            scene("study", state: state),
            scene("study-quiz", state: state, opened: "m-quiz"),
            scene("study-cards", state: state, opened: "m-cards"),
            scene("study-guide", state: state, opened: "m-guide"),
            scene("study-lesson", state: state, opened: "m-lesson"),
            scene("study-setup", state: empty, connector: true),
            scene("study-deck", state: studyDeckState(state, midnight: midnight), deck: true),
            scene("study-sources", state: studySourcesState(state, midnight: midnight)),
        ]
    }

    /// The Study state plus one Drive deck read as pages (made-up course data).
    static func studyDeckState(_ state: [String: Any], midnight: Double) -> [String: Any] {
        var withDeck = state
        withDeck["sources"] = [[
            "id": "src-7", "course_id": "qa:cs101", "kind": "drive", "title": "Lecture 7: Pointers",
            "url": "https://docs.google.com/presentation/d/qa-lecture-7", "chars": 9400,
            "created_at": midnight - 2 * 86400, "pages": 12, "deck_status": "ready",
        ]]
        return withDeck
    }

    /// The Study state with one deck in each read state: ready, still reading,
    /// and failed with the service's reason (made-up course data).
    static func studySourcesState(_ state: [String: Any], midnight: Double) -> [String: Any] {
        var withSources = state
        // One assignment and one made item, so the sources sit inside the panel's cap.
        withSources["assignments"] = Array((state["assignments"] as? [[String: Any]] ?? []).prefix(1))
        withSources["materials"] = Array((state["materials"] as? [[String: Any]] ?? []).prefix(1))
        withSources["sources"] = [
            ["id": "src-7", "course_id": "qa:cs101", "kind": "drive", "title": "Lecture 7: Pointers",
             "url": "https://docs.google.com/presentation/d/qa-lecture-7", "chars": 9400,
             "created_at": midnight - 2 * 86400, "pages": 12, "deck_status": "ready"],
            ["id": "src-8", "course_id": "qa:cs101", "kind": "drive", "title": "Lecture 8: Structs",
             "url": "https://docs.google.com/presentation/d/qa-lecture-8", "chars": 7100,
             "created_at": midnight - 86400, "pages": 0, "deck_status": "reading"],
            ["id": "src-9", "course_id": "qa:cs101", "kind": "drive", "title": "Lecture 9: Linked lists",
             "url": "https://docs.google.com/presentation/d/qa-lecture-9", "chars": 6200,
             "created_at": midnight - 3600, "pages": 0, "deck_status": "failed",
             "deck_error": "Google took too long to send the slides."],
        ]
        return withSources
    }

    /// Twelve pages of the made-up "Lecture 7: Pointers" deck.
    static func studyDeckPages() -> [[String: Any]] {
        let titles = ["Pointers", "Memory as boxes", "Addresses", "The & operator", "The * operator",
                      "Null pointers", "Pointer arithmetic", "Arrays and pointers", "Passing by pointer",
                      "Dangling pointers", "Common mistakes", "Summary"]
        return titles.enumerated().map { index, title -> [String: Any] in
            var page: [String: Any] = [
                "page": index + 1, "title": title,
                "points": ["\(title): the main idea in one line", "A short example in C"],
                "topics": ["pointers"],
            ]
            if index == 0 { page["figure"] = "A box and arrow diagram" }
            return page
        }
    }

    /// Answers the routes the tab calls; a write is acknowledged and never kept.
    static func studyTransport(state: [String: Any], midnight: Double) -> StudyModel.Transport {
        { request in
            let path = request.url?.path ?? ""
            func reply(_ object: Any, status: Int = 200) throws -> (Data, URLResponse) {
                (try JSONSerialization.data(withJSONObject: object),
                 HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!)
            }
            let prefix = "/study/materials/"
            if path.hasPrefix(prefix) {
                let rest = String(path.dropFirst(prefix.count))
                if rest.hasSuffix("/attempt") { return try reply(["best_score": 0.83]) }
                if request.httpMethod == "DELETE" { return try reply(["deleted": true]) }
                let id = rest.removingPercentEncoding ?? rest
                if ["m-guide", "m-quiz", "m-lesson", "m-cards"].contains(id) {
                    return try reply(studyMaterial(id, midnight: midnight))
                }
                return try reply(["detail": "not_found", "message": "That material is gone."], status: 404)
            }
            if path == "/study/generate" { return try reply(studyMaterial("m-quiz", midnight: midnight)) }
            if path == "/study/connector" { return try reply(state["connector"] ?? [String: Any]()) }
            if path == "/study/import" {
                return try reply(["courses": 0, "assignments": 0, "pages": [], "state": state])
            }
            return try reply(state)
        }
    }

    static func studyConnector(ready: Bool) -> [String: Any] {
        [
            "provider": "openrouter", "model_id": "google/gemini-3.8-flash", "ready": ready,
            "source": ready ? "study" : "none",
            "providers": [
                ["id": "openrouter", "label": "OpenRouter", "default_model": "google/gemini-3.8-flash",
                 "models": [["id": "google/gemini-3.8-flash", "label": "Gemini 3.8 Flash"]],
                 "key_url": "https://openrouter.ai/keys", "key_hint": "sk-or-…"],
                ["id": "gemini", "label": "Gemini API", "default_model": "gemini-3.8-flash",
                 "models": [["id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash"]],
                 "key_url": "https://aistudio.google.com/apikey", "key_hint": "AIza…"],
            ],
        ]
    }

    static func studyState(midnight: Double) -> [String: Any] {
        func at(_ days: Double, _ hour: Double) -> Double { midnight + days * 86400 + hour * 3600 }
        let night = 23 + 59.0 / 60
        let courses: [[String: Any]] = [
            ["id": "qa:cs101", "name": "Introduction to Programming", "code": "CS 101", "grade": "B+", "score": 87.5,
             "url": "https://canvas.example.edu/courses/101", "due_count": 3, "sample": false],
            ["id": "qa:math110", "name": "Calculus I", "code": "MATH 110",
             "grade": "B+", "score": 88.4, "url": "https://canvas.example.edu/courses/102", "due_count": 2, "sample": false],
            ["id": "qa:writ100", "name": "Writing and Rhetoric", "code": "WRIT 100", "grade": "A", "score": 95.0,
             "url": "https://canvas.example.edu/courses/103", "due_count": 2, "sample": false],
            ["id": "qa:phys120", "name": "Introduction to Physics I", "code": "PHYS 120", "grade": "B", "score": 84.1,
             "url": "https://canvas.example.edu/courses/104", "due_count": 1, "sample": false],
        ]
        func item(_ id: String, _ course: String, _ courseName: String, _ title: String, kind: String = "assignment",
                  due: Double, points: Double, status: String = "upcoming") -> [String: Any] {
            ["id": "qa:" + id, "course_id": course, "course_name": courseName, "title": title, "kind": kind,
             "due_ts": due, "all_day": false, "points": points, "score": NSNull(), "status": status,
             "url": "https://canvas.example.edu/assignments/" + id, "sample": false]
        }
        let assignments: [[String: Any]] = [
            item("lab4", "qa:cs101", "Introduction to Programming", "Lab 4: Strings", due: at(-2, night), points: 20,
                 status: "missing"),
            item("pset6", "qa:math110", "Calculus I", "Problem set 6",
                 due: at(0, 17), points: 30),
            item("lab5", "qa:cs101", "Introduction to Programming", "Lab 5: Lists", due: at(0, night), points: 20),
            item("quiz3", "qa:cs101", "Introduction to Programming", "Quiz 3: Loops", kind: "quiz",
                 due: at(1, 10), points: 10),
            item("essay", "qa:writ100", "Writing and Rhetoric", "Essay draft: rhetorical analysis", due: at(1, night),
                 points: 50),
            item("midterm", "qa:phys120", "Introduction to Physics I", "Midterm 1", kind: "exam", due: at(3, 14),
                 points: 100),
            item("reading7", "qa:math110", "Calculus I", "Reading: Section 3.4",
                 kind: "reading", due: at(4, night), points: 0),
            item("post5", "qa:writ100", "Writing and Rhetoric", "Discussion post 5", kind: "discussion",
                 due: at(5, night), points: 5),
        ]
        func summary(_ id: String, _ kind: String, _ title: String, count: Int, best: Double?, hoursAgo: Double) -> [String: Any] {
            ["id": id, "kind": kind, "title": title, "course_id": "qa:cs101", "assignment_id": "qa:lab5",
             "created_at": midnight + 10 * 3600 - hoursAgo * 3600, "count": count,
             "best_score": best.map { $0 as Any } ?? (NSNull() as Any), "sample": false]
        }
        let materials: [[String: Any]] = [
            summary("m-quiz", "quiz", "Lists and loops: practice quiz", count: 6, best: 0.83, hoursAgo: 1),
            summary("m-cards", "flashcards", "Python lists: flash cards", count: 8, best: nil, hoursAgo: 5),
            summary("m-lesson", "lesson", "Looping over a list, step by step", count: 4, best: nil, hoursAgo: 26),
            summary("m-guide", "guide", "Lab 5 study guide: lists and loops", count: 4, best: nil, hoursAgo: 50),
        ]
        return ["connector": studyConnector(ready: true), "sample": false, "last_import": midnight + 9 * 3600,
                "courses": courses, "assignments": assignments, "materials": materials]
    }

    /// One full material of each kind, written for CS 101's Lab 5.
    static func studyMaterial(_ id: String, midnight: Double) -> [String: Any] {
        let body: [String: Any]
        let kind: String
        let title: String
        switch id {
        case "m-guide":
            kind = "guide"; title = "Lab 5 study guide: lists and loops"
            body = [
                "summary": "A list holds values in order, can change after it is made, and is read by position starting at 0. Loops let you visit each item without writing the same line again, which is most of what Lab 5 asks for.",
                "sections": [
                    ["heading": "Making and reading lists", "points": [
                        "Square brackets make a list: scores = [88, 92, 75].",
                        "Indexing starts at 0, so scores[0] is 88 and scores[-1] is the last item, 75.",
                        "len(scores) is the number of items, here 3; the last index is always len(scores) - 1."]],
                    ["heading": "Changing a list", "points": [
                        "append(x) adds one item to the end; insert(i, x) puts it at position i.",
                        "pop() removes and returns the last item; remove(x) deletes the first item equal to x.",
                        "Lists are mutable: scores[1] = 95 changes the list in place. Strings and tuples are not."]],
                    ["heading": "Looping over a list", "points": [
                        "for score in scores: visits each item in order; you get the value, not the position.",
                        "for i in range(len(scores)): gives you positions, useful when you need to change items.",
                        "enumerate(scores) gives both: for i, score in enumerate(scores)."]],
                    ["heading": "Common mistakes", "points": [
                        "scores[len(scores)] raises IndexError: the last index is one less than the length.",
                        "Removing items from a list while looping over it skips items; loop over a copy instead.",
                        "b = a does not copy a list; both names point at the same list. Use a.copy() or a[:]."]],
                ],
                "key_terms": [
                    ["term": "index", "meaning": "An item's position in a list, counted from 0."],
                    ["term": "mutable", "meaning": "Can be changed after it is created, like a list."],
                    ["term": "slice", "meaning": "Part of a list, such as scores[1:3], which makes a new list."],
                    ["term": "iteration", "meaning": "One pass through the body of a loop."],
                ],
                "practice": [
                    "Write a loop that adds up the numbers in [4, 8, 15, 16, 23, 42] without using sum().",
                    "Given names = [\"Ana\", \"Bo\", \"Cy\"], print each name with its position, starting at 1.",
                    "Make a new list holding only the even numbers from range(1, 21).",
                ],
            ]
        case "m-quiz":
            kind = "quiz"; title = "Lists and loops: practice quiz"
            body = ["questions": [
                ["prompt": "What does nums[-1] give for nums = [3, 6, 9]?",
                 "choices": ["3", "6", "9", "An IndexError"], "answer": 2,
                 "why": "A negative index counts from the end, so -1 is the last item, 9."],
                ["prompt": "After nums = [1, 2] and nums.append([3, 4]), what is len(nums)?",
                 "choices": ["2", "3", "4", "It raises an error"], "answer": 1,
                 "why": "append adds its argument as one item, so the list becomes [1, 2, [3, 4]] with 3 items. extend would add 3 and 4 separately."],
                ["prompt": "How many times does the body of for i in range(2, 10, 3): run?",
                 "choices": ["2", "3", "4", "8"], "answer": 1,
                 "why": "range(2, 10, 3) gives 2, 5 and 8, then stops before 10: three passes."],
                ["prompt": "Which line makes a separate copy of the list a?",
                 "choices": ["b = a", "b = a.copy()", "b == a", "b = [a]"], "answer": 1,
                 "why": "b = a gives the same list a second name; a.copy() (or a[:]) makes a new list with the same items."],
                ["prompt": "What does this print? total = 0, then for x in [2, 4, 6]: total += x, then print(total)",
                 "choices": ["6", "12", "246", "[2, 4, 6]"], "answer": 1,
                 "why": "The loop adds 2, then 4, then 6 to total: 0 + 2 + 4 + 6 = 12."],
                ["prompt": "What is [n * n for n in range(4)]?",
                 "choices": ["[1, 4, 9, 16]", "[0, 1, 4, 9]", "[0, 1, 2, 3]", "[0, 2, 4, 6]"], "answer": 1,
                 "why": "range(4) is 0, 1, 2, 3, and squaring each gives 0, 1, 4, 9."],
            ]]
        case "m-lesson":
            kind = "lesson"; title = "Looping over a list, step by step"
            body = ["steps": [
                ["title": "A list is a row of numbered boxes",
                 "explain": "A list keeps values in order. Each one sits at a position called its index, and the first index is 0, not 1.",
                 "example": "pets = [\"cat\", \"dog\", \"fish\"]\nprint(pets[0])   # cat\nprint(pets[2])   # fish",
                 "check": ["prompt": "For pets = [\"cat\", \"dog\", \"fish\"], what is pets[1]?",
                           "choices": ["\"cat\"", "\"dog\"", "\"fish\""], "answer": 1,
                           "why": "Index 0 is \"cat\", so index 1 is the second item, \"dog\"."]],
                ["title": "A for loop visits every item",
                 "explain": "for name in pets: runs the indented lines once for each item, with name set to that item. You don't manage the index yourself.",
                 "example": "for name in pets:\n    print(\"I have a\", name)",
                 "check": ["prompt": "How many lines does that loop print?",
                           "choices": ["1", "2", "3"], "answer": 2,
                           "why": "The list has three items, so the body runs three times."]],
                ["title": "Keep a running total",
                 "explain": "Make a variable before the loop and update it inside. After the loop it holds the answer. This is the pattern behind sums, counts and averages.",
                 "example": "scores = [80, 90, 100]\ntotal = 0\nfor s in scores:\n    total += s\nprint(total / len(scores))   # 90.0",
                 "check": ["prompt": "Where must total = 0 go?",
                           "choices": ["Before the loop", "Inside the loop", "After the loop"], "answer": 0,
                           "why": "Inside the loop it would reset to 0 on every pass and only the last score would count."]],
                ["title": "When you need the position too",
                 "explain": "enumerate gives each item with its index, which you need to change items in place or to print numbered lines.",
                 "example": "for i, s in enumerate(scores):\n    scores[i] = s + 5   # a 5-point curve",
                 "check": NSNull()],
            ]]
        default:
            kind = "flashcards"; title = "Python lists: flash cards"
            body = ["cards": [
                ["front": "What index does a Python list start at?", "back": "0. The last item is at len(list) - 1, or -1."],
                ["front": "append vs. extend", "back": "append adds one item (even a whole list); extend adds each item of another list."],
                ["front": "What does pop() return?", "back": "The item it removes, the last one unless you give an index."],
                ["front": "nums[1:3] for nums = [10, 20, 30, 40]", "back": "[20, 30]: from index 1 up to, not including, index 3."],
                ["front": "How do you copy a list?", "back": "a.copy() or a[:]. Plain b = a shares the same list."],
                ["front": "range(5) gives…", "back": "0, 1, 2, 3, 4: five numbers, stopping before 5."],
                ["front": "Loop with index and value", "back": "for i, x in enumerate(items):"],
                ["front": "Why not remove items while looping over a list?", "back": "The list shifts under the loop and items get skipped. Loop over a copy or build a new list."],
            ]]
        }
        return ["id": id, "kind": kind, "title": title, "course_id": "qa:cs101", "assignment_id": "qa:lab5",
                "created_at": midnight + 9 * 3600, "model": "google/gemini-3.8-flash", "sample": false,
                "best_score": id == "m-quiz" ? (0.83 as Any) : (NSNull() as Any), "body": body]
    }
}
#endif

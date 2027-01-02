// Contract for the notch Brief's summary and row details
// (app/Sources/HarborApp/BriefSummary.swift). Compiled with NotchTabChecks.swift;
// NotchDayChecks.swift calls briefSummaryChecks. Pure logic: never launches Harbor
// or contacts its service.
import Foundation

func briefSummaryChecks(_ check: (Bool, String) -> Void, dayStart: Double, now: Double) {
    // A composed brief in the service's shape (brief.py _render_brief).
    let text = """
    Good afternoon, Sam — Saturday, October 17. ☀️

    **🧭 Keeping in mind**
    - PA 2 is due tonight, and you said you want to finish CMP 22 strong.
    - Priya is in today's messages.

    **📅 Today**
    - All day – PA 2 [CMP-22-04]

    **✅ Reminders due today**
    - 11:59 PM – PA 2 (overdue)

    **📧 Inbox — 12 emails · 5 unread**
    **Worth a look**
    - Advisor: Thesis meeting moved
    - Tech Week: starts today

    ## 💬 Messages
    **👤 Priya**
    - Asked about dinner at 7.

    Let me know if you'd like me to dig into any of these or draft a reply.
    """
    let brief = BriefV.composedParse(text)
    check(brief.sections.map(\.kind) == [.keeping, .calendar, .reminders, .mail, .messages],
          "sections by header, greeting and closing dropped: \(brief.sections.map(\.kind))")
    check(BriefV.composedKeeping(brief) == ["PA 2 is due tonight, and you said you want to finish CMP 22 strong.", "Priya is in today's messages."],
          "the summary has no mail, messages or calendar prose: \(BriefV.composedKeeping(brief))")
    check(BriefV.composedIntro(brief).isEmpty, "no How Harbor works section after the first day")
    check(BriefV.composedLines(brief, .mail) == ["Worth a look", "Advisor: Thesis meeting moved", "Tech Week: starts today"],
          "sub-headers stay in their section: \(BriefV.composedLines(brief, .mail))")
    check(BriefV.composedLines(brief, .messages) == ["👤 Priya", "Asked about dinner at 7."], "a # header opens Messages: \(BriefV.composedLines(brief, .messages))")
    check(!brief.sections.flatMap(\.lines).contains { $0.contains("**") || $0.hasPrefix("- ") || $0.contains("Let me know") },
          "plain lines only")
    check(BriefV.composedParse("Harbor is still syncing your calendar and mail.").sections.isEmpty,
          "a brief without sections gives no summary")
    check(BriefV.composedHeader("**Bold** and more") == nil && BriefV.composedHeader("#hashtag") == nil
          && BriefV.composedHeader("### Messages") == "Messages", "only whole-line headers count")

    // A conversation named like a section stays a Messages sub-header.
    let named = BriefV.composedParse("""
    **💬 Messages**
    **👤 Maile Kahale**
    - Sent the notes.
    **👥 Today Club**
    - Moved to 6.
    **👤 Sam**
    - Said hi.
    """)
    check(named.sections.map(\.kind) == [.messages],
          "a person named Maile or Today opens no section: \(named.sections.map(\.kind))")
    check(BriefV.composedLines(named, .messages) == ["👤 Maile Kahale", "Sent the notes.", "👥 Today Club", "Moved to 6.", "👤 Sam", "Said hi."],
          "every conversation stays in Messages: \(BriefV.composedLines(named, .messages))")

    // Upcoming: the week's events and reminders, without today's remaining calendar.
    let hour = 3600.0
    let dayEnd = dayStart + 24 * hour
    let reply: [String: Any] = ["commitments": [
        ["id": "a", "title": "Standup", "when_ts": now + hour, "source": "calendar", "kind": "event"],
        ["id": "b", "title": "Essay outline", "when_ts": now + 2 * hour, "source": "reminders", "kind": "reminder"],
        ["id": "c", "title": "NSU startup club", "when_ts": dayEnd + 18 * hour, "source": "calendar", "kind": "event"],
        ["id": "d", "title": "nothing", "when_ts": dayEnd + hour, "source": "reminders", "kind": "reminder"],
        ["id": "e", "title": "Far away", "when_ts": now + 8 * 86400, "source": "calendar", "kind": "event"],
        ["id": "f", "title": "Past", "when_ts": now - hour, "source": "reminders", "kind": "reminder"],
        ["id": "g", "title": "Holiday", "when_ts": dayEnd, "source": "calendar", "kind": "event", "all_day": 1],
        ["title": "no id", "when_ts": now],
    ]]
    let items = BriefV.upcomingParseList(reply)
    check(items?.count == 7, "rows without an id are skipped")
    let soon = BriefV.upcomingSoon(items ?? [], after: now, dayEnd: dayEnd)
    check(soon.map(\.id) == ["b", "g", "c"], "SOON: reminders later today, then the coming week: \(soon.map(\.id))")
    check(soon[1].allDay && !soon[0].allDay, "all-day flag")
    check(BriefV.upcomingParseList(["detail": "x"]) == nil, "an unreadable reply is unknown, not empty")
    check(BriefV.upcomingSoon(items ?? [], after: now, dayEnd: dayEnd, limit: 1).map(\.id) == ["b"], "limit")

    // Row details.
    let cal = BriefV.detailCalendar(allDay: ["PA 2"], events: [("Club", dayStart + 15 * hour, dayStart + 16 * hour),
                                                              ("Call", dayStart + 18 * hour, nil)],
                                   unsynced: false, clock: BriefFns.clockHours(dayStart: dayStart, hour: hour))
    check(cal.lines.map(\.leading) == ["All day", "15–16", "18"] && cal.source == .calendar, "calendar details: all-day first")
    check(BriefV.detailCalendar(allDay: [], events: [], unsynced: true, clock: BriefFns.clockBlank).lines.first?.muted == true,
          "unsynced calendar details are dim")
    let inbox = [BriefNeed(title: "Can you review my draft?", sender: "Jordan", person: true, received: now - 2 * hour),
                 BriefNeed(title: "Thesis meeting", sender: "Prof. Lee", person: true, received: now - hour),
                 BriefNeed(title: "Tech Week starts today", sender: "NSU Events", received: now),
                 BriefNeed(title: "50% off everything", sender: "Shop", received: now),
                 BriefNeed(title: "nothing")]
    let mail = BriefV.detailMail(needing: inbox, ready: true)
    check(mail.lines.map(\.text) == ["Prof. Lee · Thesis meeting", "Jordan · Can you review my draft?",
                                     "NSU Events · Tech Week starts today", "1 newsletter or promo left out"] && mail.source == .mail,
          "mail details: people first, sender and subject, then the bulk left out: \(mail.lines.map(\.text))")
    // With the composed summary: its mail section first, then only the emails it doesn't name.
    let summarized = BriefV.detailMail(needing: inbox, ready: true,
                                      summary: ["Worth a look", "Advisor: Thesis meeting moved to Tuesday", "Other mail", "3 newsletters"])
    check(summarized.lines.map(\.text) == ["Worth a look", "Advisor: Thesis meeting moved to Tuesday", "Other mail", "3 newsletters",
                                           "Needs you", "Jordan · Can you review my draft?", "NSU Events · Tech Week starts today",
                                           "1 newsletter or promo left out"],
          "mail details: the summary, then needing emails it doesn't already name: \(summarized.lines.map(\.text))")
    check(!BriefV.detailMail(needing: inbox, ready: true, summary: ["Tech Week: starts today!"]).lines.contains { $0.text.contains("NSU") },
          "punctuation doesn't hide a repeat")
    // A written summary replaces the summary's sender-and-subject section; the needing list follows.
    let written = BriefV.detailMail(needing: inbox, ready: true,
                                   summary: ["Worth a look", "Advisor: Thesis meeting moved to Tuesday"],
                                   prose: "Prof. Lee moved your thesis meeting to Tuesday. The rest is promos.")
    check(written.lines.first?.text == "Prof. Lee moved your thesis meeting to Tuesday. The rest is promos."
          && written.lines.first?.paragraph == true && !written.lines.contains { $0.text == "Worth a look" }
          && written.lines.contains { $0.text == "Jordan · Can you review my draft?" }
          && !written.lines.contains { $0.text == "Prof. Lee · Thesis meeting" },
          "the written summary leads, the needing emails it doesn't name follow: \(written.lines.map(\.text))")
    check(BriefV.detailMail(needing: inbox, ready: true, summary: nil, prose: "Quiet day.").lines.first?.text == "Quiet day.",
          "with a written summary there's no 'arrives later' note")
    check(BriefV.mailIsPrivate("Re: Private details omitted.") && BriefV.mailIsPrivate("Invitation: Private details omitted.")
          && BriefV.mailShown([BriefNeed(title: "Re: Private details omitted.", sender: "John Quill", person: true)]).isEmpty
          && BriefV.mailPrivateCount([BriefNeed(title: "Re: Private details omitted.")]) == 1
          && BriefV.mailIsPrivate("Deadline notice (private details omitted).")
          && BriefV.mailIsPrivate("Unverified security incident notice (details omitted)."),
          "a withheld subject behind Re: is counted, never listed")
    let wordless = [BriefNeed(title: "🎉🎉", sender: "Ann", person: true)]
    check(BriefV.detailMail(needing: wordless, ready: true, summary: ["Worth a look"]).lines.contains { $0.text == "Ann · 🎉🎉" }
          && BriefV.mailRow(overview: "Quiet", needing: wordless) == "Quiet · 1 needs you",
          "a subject without words from someone is still listed and counted")
    // A quick reply's subject is never a reason to hide it: only a sender-less placeholder is.
    let quick = ["Yes", "?", "ok", "no", ""].enumerated().map {
        BriefNeed(title: $0.element, sender: "Friend \($0.offset)", person: true, received: now - Double($0.offset))
    }
    check(BriefV.mailShown(quick).map(\.line) == ["Friend 0 · Yes", "Friend 1 · ?", "Friend 2 · ok", "Friend 3 · no",
                                                 "Friend 4 · (no subject)"]
          && BriefV.mailShown([BriefNeed(title: "nothing"), BriefNeed(title: "?")]).isEmpty,
          "mail from someone titled Yes, ?, ok, no or nothing at all is listed: \(BriefV.mailShown(quick).map(\.line))")
    check(BriefV.mailRow(overview: "Office hours", needing: [BriefNeed(title: "Office hours", sender: "John", person: true),
                                                           BriefNeed(title: "Canceled: Office hours", sender: "John", person: true)])
            == "Office hours · 1 needs you", "repeats count once, as the details list them")
    check(BriefV.mailRow(overview: "Mostly delivery updates and newsletters", needing: inbox)
            == "Mostly delivery updates and newsletters · 3 need you"
          && BriefV.mailRow(overview: "12 new, mostly newsletters and promos", needing: [BriefNeed(title: "50% off")])
            == "Nothing needs you · 12 new, mostly newsletters and promos"
          && BriefV.mailRow(overview: "Quiet", needing: [BriefNeed(title: "Private details omitted.")]) == "Quiet · 1 needs you",
          "MAIL row: the gist and how many need you; promos don't count, private emails do")
    check(BriefV.mailDescribe(BriefNeed(title: "Lunch plans")) == "Lunch plans" && BriefV.mailDescribe(BriefNeed(title: "Re: lunch")) == "lunch", "no sender: the subject alone, its prefix moved to the tag")
    check(BriefV.mailDescribe(BriefNeed(title: "x", sender: "Ann")) == "Ann · x", "sender and subject")
    // Names not addresses, repeats collapsed, prefixes as tags, private subjects counted.
    let messy = [
        BriefNeed(title: "Riverton Community Office Hours", sender: "John Quill <john@example.edu>", person: true, received: now - 60),
        BriefNeed(title: "Re: Riverton Community Office Hours", sender: "John Quill <john@example.edu>", person: true, received: now - 120),
        BriefNeed(title: "Canceled: Riverton Community Office Hours", sender: "John Quill", person: true, received: now - 180),
        BriefNeed(title: "Private details omitted.", sender: "Bank", received: now),
        BriefNeed(title: "Private details omitted.", sender: "Bank", received: now - 5),
        BriefNeed(title: "Re: Re: Lunch Friday?", sender: "<sam@example.com>", person: true, received: now - 300),
    ]
    let collapsed = BriefV.mailShown(messy)
    check(collapsed == [BriefMail.Shown(tag: "Canceled", text: "John Quill · Riverton Community Office Hours", count: 3,
                                        subject: "Riverton Community Office Hours"),
                        BriefMail.Shown(tag: "Re", text: "sam@example.com · Lunch Friday?", count: 1, subject: "Lunch Friday?")],
          "one line per sender and subject, no brackets, prefix as a tag: \(collapsed)")
    let messyDetail = BriefV.detailMail(needing: messy, ready: true)
    check(messyDetail.lines.map(\.text) == ["John Quill · Riverton Community Office Hours ×3", "sam@example.com · Lunch Friday?",
                                            "2 private emails not shown"] && messyDetail.lines[1].leading == "Re"
          && messyDetail.lines[0].leading == "Canceled"
          && !messyDetail.lines.contains { $0.text.contains("Private details omitted") || $0.text.contains("<") },
          "mail details: ×N, a muted tag, and private subjects counted, never shown: \(messyDetail.lines.map(\.text))")
    check(BriefV.shownRowLine(collapsed[0]) == "Canceled: John Quill · Riverton Community Office Hours ×3" && BriefV.shownRowLine(collapsed[1]) == BriefV.shownLine(collapsed[1]),
          "a cancellation stays visible in the row, which has no tag column")
    check(BriefV.mailSplitPrefix("Updated invitation: Standup") == ("Updated", "Standup")
          && BriefV.mailSplitPrefix("Re:") == ("Re", "Re:") && BriefV.mailSplitPrefix("Note: bring IDs") == ("", "Note: bring IDs"),
          "only known prefixes become tags")
    check(BriefV.mailDisplayName("\"Quill, John\" <j@x.edu>") == "Quill, John" && BriefV.mailDisplayName("<j@x.edu>") == "j@x.edu",
          "display names")
    check(BriefV.detailMail(needing: [], ready: false).lines.map(\.text) == ["Mail hasn't been checked yet"],
          "unread mail details")
    check(BriefV.detailMail(needing: [BriefNeed(title: "50% off")], ready: true).lines.map(\.text) == ["1 newsletter or promo left out"],
          "only bulk: says so")

    let texts = [BriefNeed(title: "Priya: are we still on for dinner?", sender: "Priya", received: now - hour),
                 BriefNeed(title: "Priya: lmk!", sender: "Priya", received: now - 600),
                 BriefNeed(title: "Mom: call me", sender: "Mom", received: now - 3 * hour),
                 BriefNeed(title: "Sam: thanks!", sender: "Sam", received: now - 60, replied: true),
                 BriefNeed(title: "Ravi: see you there", received: now - 5 * hour),
                 BriefNeed(title: "nothing")]
    let waiting = BriefV.textsWaiting(texts)
    check(waiting == [BriefTexts.Person(name: "Priya", count: 2, latest: now - 600),
                      BriefTexts.Person(name: "Mom", count: 1, latest: now - 3 * hour),
                      BriefTexts.Person(name: "Ravi", count: 1, latest: now - 5 * hour)],
          "one entry per person waiting, newest first; answered and placeholder texts left out: \(waiting)")
    let detail = BriefV.detailTexts(needing: texts, ready: true, age: BriefFns.ageNow(now))
    check(detail.lines.map(\.text) == ["Priya · 2 texts", "Mom · 1 text", "Ravi · 1 text"] && detail.lines.map(\.leading) == ["10m", "3h", "5h"]
          && detail.source == .messages, "texts details: who, how many, how long: \(detail.lines.map(\.text))")
    // With the composed summary: its messages section without quotes or the people listed under it.
    let composedTexts = BriefV.detailTexts(needing: texts, ready: true,
                                          summary: ["Priya · 2 messages, latest 1:40 PM — Priya: \u{201C}lmk!\u{201D}",
                                                    "Sam · 2 messages, latest 10:00 AM — Me: \u{201C}np\u{201D}",
                                                    "Book club · 9 messages, latest 9:00 AM — Ann: \u{201C}see \u{201D}\u{201C}you\u{201D}",
                                                    "…and 2 other conversation(s)."],
                                          age: BriefFns.ageOneHour)
    check(composedTexts.lines.map(\.text) == ["Sam · 2 messages, latest 10:00 AM", "Book club · 9 messages, latest 9:00 AM",
                                              "…and 2 other conversation(s).", "Waiting on you", "Priya · 2 texts", "Mom · 1 text",
                                              "Ravi · 1 text"]
          && !composedTexts.lines.contains { $0.text.contains("lmk") || $0.text.contains("np") || $0.text.contains("\u{201C}") },
          "texts details: the summary without quotes or waiting people, then who's waiting: \(composedTexts.lines.map(\.text))")
    check(BriefV.textsRowOverview(overview: "Mostly family check-ins", people: waiting) == "Mostly family check-ins · 3 waiting on you"
          && BriefV.textsRowOverview(overview: "Quiet", people: []) == "Quiet · nobody waiting",
          "TEXTS row: the gist and how many are waiting")
    let crowd = (1...8).map { BriefNeed(title: "P\($0): hi", sender: "P\($0)", received: now - Double($0) * 60) }
    let crowded = BriefV.detailTexts(needing: crowd, ready: true, age: BriefFns.ageBlank)
    check(crowded.lines.count == 8 && BriefV.detailFoldedCount(crowded) == 2
          && BriefV.detailVisible(crowded, showAll: false).map(\.text).last == "+2 more · Show all"
          && BriefV.detailVisible(crowded, showAll: false).last?.toggle == true && BriefV.detailVisible(crowded, showAll: false).count == 7
          && BriefV.detailVisible(crowded, showAll: true).filter { !$0.toggle }.count == 8
          && BriefV.detailVisible(crowded, showAll: true).last?.text == BriefDetail.showFewer,
          "more than six waiting: the rest wait under +N more · Show all, and open in place")
    check(BriefV.textsWaiting([BriefNeed(title: "ok", sender: "Priya", received: now - 60), BriefNeed(title: "?", sender: "Mom", received: now - 120)]).map(\.name)
            == ["Priya", "Mom"], "a text that only says ok or ? still waits on you")
    // No composed summary today: the dropdowns say so first instead of silently dropping it.
    let unsummarizedMail = BriefV.detailMail(needing: inbox, ready: true, summary: nil)
    check(unsummarizedMail.lines.first?.text == BriefDetail.noSummaryYet && unsummarizedMail.lines.first?.muted == true
          && unsummarizedMail.lines.dropFirst().first?.text == "Prof. Lee · Thesis meeting", "MAIL without a summary today")
    check(BriefV.detailTexts(needing: texts, ready: true, summary: nil, age: BriefFns.ageBlank).lines.first?.text == BriefDetail.noSummaryYet
          && BriefV.detailMail(needing: inbox, ready: true, summary: []).lines.first?.text != BriefDetail.noSummaryYet
          && BriefV.detailTexts(needing: texts, ready: true, needsAccess: true, summary: nil, age: BriefFns.ageBlank).lines.count == 1,
          "TEXTS without a summary today; an empty section or no access says nothing about it")
    check(BriefV.textsAge(now - 30, now: now) == "1m" && BriefV.textsAge(now - 2 * 86400, now: now) == "2d", "ages")
    check(!detail.lines.contains { $0.text.contains("dinner") || $0.text.contains("call me") }, "a text's words are never shown")
    check(BriefV.textsRow([]) == "No texts need you" && BriefV.textsRow(Array(waiting.prefix(1))) == "Priya is waiting on you"
          && BriefV.textsRow(waiting) == "Priya, Mom and Ravi are waiting on you"
          && BriefV.textsRow(waiting + [BriefTexts.Person(name: "Ann", count: 1, latest: nil)]) == "Priya, Mom and 2 others are waiting on you",
          "TEXTS row wording")
    check(BriefV.detailTexts(needing: [texts[3]], ready: true, age: BriefFns.ageBlank).lines.map(\.text) == ["No texts need you"],
          "everyone answered: no texts need you")
    check(BriefV.detailTexts(needing: [], ready: false, age: BriefFns.ageBlank).lines.first?.muted == true, "unread messages details are dim")
    let diskAccess: String = {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
            ? "Files & Folders" : "Full Disk Access"
    }()
    let locked = BriefV.detailTexts(needing: texts, ready: false, needsAccess: true, age: BriefFns.ageBlank)
    check(locked.lines.map(\.text) == ["Harbor can't read your texts until it has \(diskAccess)."]
          && locked.action?.url.hasPrefix("x-apple.systempreferences:") == true && locked.action?.url.contains("Privacy_AllFiles") == true,
          "without \(diskAccess) the details say so and link to its settings")
    check(BriefV.detailTexts(needing: texts, ready: true, age: BriefFns.ageBlank).action == nil, "readable texts open Messages")
    check(BriefV.textsName(BriefNeed(title: "Me: on my way")) == "Me" && BriefV.textsWaiting([BriefNeed(title: "Me: on my way")]).isEmpty,
          "your own text never waits on you")
    let week = BriefV.detailSoon(soon, when: BriefFns.whenSunLater)
    check(week.lines.map(\.text) == ["Essay outline", "Holiday", "NSU startup club"] && week.source == .reminders,
          "SOON details open the first item's app")
    check(BriefV.detailSoon(nil, when: BriefFns.whenBlank).lines.first?.muted == true
          && BriefV.detailSoon([], when: BriefFns.whenBlank).lines.map(\.text) == ["Nothing in the next week"], "SOON details when unknown or empty")
    briefTileChecks(check, dayStart: dayStart, now: now, soon: soon)
    briefExtraVectors(check)
}

/// The Brief's count tiles: a tile's number is what its list holds.
func briefTileChecks(_ check: (Bool, String) -> Void, dayStart: Double, now: Double, soon: [UpcomingItem]) {
    let dayEnd = dayStart + 86400
    let clock = BriefTimeFn("clock_3pm_9am") { t in t == now + 3600 ? "3 PM" : "9 AM" }
    // Today: overdue first, then due today by time, then Day tasks; a task
    // made from a reminder ("Review: …" too) is listed once; later due dates
    // and junk titles stay out.
    let dated = [
        BriefTodo(id: "late", title: "Return library book", due: now - 7200),
        BriefTodo(id: "pa2", title: "PA 2", due: now + 3600),
        BriefTodo(id: "allday", title: "Pay rent", due: dayStart + 1, allDay: true),
        BriefTodo(id: "next-week", title: "Essay outline", due: dayEnd + 3 * 86400),
        BriefTodo(id: "junk", title: "…", due: now + 60),
    ]
    let tasks = [BriefTodo(id: "t1", title: "Review: PA 2"), BriefTodo(id: "t2", title: "Call the bank", start: now + 3600),
                 BriefTodo(id: "t3", title: "Stretch")]
    let todos = BriefV.tilesTodo(dated: dated, tasks: tasks, now: now, dayStart: dayStart, dayEnd: dayEnd, isToday: true)
    check(todos.map(\.id) == ["late", "allday", "pa2", "t2", "t3"],
          "Today: overdue, then due today, then tasks, each once: \(todos.map(\.id))")
    check(BriefV.tilesTodo(dated: dated, tasks: [], now: now, dayStart: dayStart, dayEnd: dayEnd, isToday: false)
            .map(\.id) == ["allday", "late", "pa2"],
          "another day has nothing overdue: what's due that day, by time")
    let todayList = BriefV.tilesTodayDetail(todos, now: now, dayStart: dayStart, clock: clock)
    check(todayList.lines.map(\.leading) == ["Overdue", "Today", "Due 3 PM", "3 PM", "To do"]
            && todayList.lines.count == todos.count,
          "Today's list holds exactly its count, labelled: \(todayList.lines.map(\.leading))")
    let many = (0..<11).map { BriefTodo(id: "m\($0)", title: "Task \($0)") }
    let long = BriefV.tilesTodayDetail(many, now: now, dayStart: dayStart, clock: clock)
    check(long.lines.count == many.count && BriefV.detailFoldedCount(long) == 3
          && BriefV.detailVisible(long, showAll: false).count == BriefTiles.shown + 1
          && BriefV.detailVisible(long, showAll: false).last?.text == "+3 more · Show all"
          && BriefV.detailVisible(long, showAll: true).filter { !$0.toggle }.map(\.id) == long.lines.map(\.id),
          "a long Today list says how many more, adding up to its count, and opens in place")
    check(BriefV.tilesTodayDetail([], now: now, dayStart: dayStart, clock: clock).lines.map(\.text) == ["Nothing to do today"],
          "a zero Today count opens on its empty state")

    // Events: today's calendar, then what's coming up; empty days say so.
    let calendar = BriefV.detailCalendar(allDay: [], events: [(title: "Standup", start: now + 3600, end: nil)],
                                        unsynced: false, clock: clock).lines
    let events = BriefV.tilesEventsDetail(today: calendar, unsynced: false, soon: soon, when: BriefFns.whenMon)
    check(events.lines.first?.text == "Standup" && events.lines.contains { $0.id == "soon-header" }
            && events.lines.filter { $0.id.hasPrefix("soon-") && $0.id != "soon-header" }.count == soon.count
            && events.source == .calendar,
          "Events lists today's calendar, then what's coming up")
    let empty = BriefV.tilesEventsDetail(today: [], unsynced: false, soon: [], when: BriefFns.whenBlank)
    check(empty.lines.map(\.text) == ["Nothing scheduled today"] && empty.lines[0].leading.isEmpty,
          "a zero Events count opens on Nothing scheduled today")
    check(BriefV.tilesEventsDetail(today: [], unsynced: true, soon: nil, when: BriefFns.whenBlank).lines.map(\.text)
            == ["Reading your calendar…"], "an unsynced calendar says so instead of claiming an empty day")

    // Top 3: the service's pick first, then to-dos, then the next event, each once.
    let picked = [NeedsYouRow(id: "a", label: "OVERDUE", text: "Return library book", overdue: true),
                  NeedsYouRow(id: "b", label: "MAIL", text: "“Thesis” from Advisor", overdue: false)]
    let top = BriefV.tilesTop(picked: picked, todos: todayList.lines,
                             next: BriefDetail.Line(id: "next", leading: "3 PM", text: "Standup"))
    check(top.map(\.text) == ["Return library book", "“Thesis” from Advisor", "Pay rent"],
          "Top 3 names each thing once, the service's pick first: \(top.map(\.text))")
    check(top.first?.need == picked[0] && top.last?.need == nil,
          "a Top 3 line from Needs you carries its row for Clear; a to-do line doesn't")
    check(BriefV.tilesTop(picked: [], todos: [], next: BriefDetail.Line(id: "next", leading: "3 PM", text: "Standup"))
            .map(\.text) == ["Standup"], "a quiet day's Top 3 is the next event")
    check(BriefV.tilesTop(picked: [], todos: BriefV.tilesTodayDetail([], now: now, dayStart: dayStart, clock: clock).lines, next: nil).isEmpty,
          "an empty state is never a Top 3 item")

    // Under the Top 3: the regular MAIL and TEXTS summaries, nothing new.
    let inbox = [BriefNeed(title: "Thesis meeting", sender: "Prof. Lee", person: true, received: now - 3600)]
    let chats = [BriefNeed(title: "dinner?", sender: "Priya", person: true, received: now - 600)]
    let prose = "Prof. Lee moved your thesis meeting to Tuesday. The rest is newsletters."
    func rows(mailReady: Bool?, textsReady: Bool?, access: Bool = false, overviews: Bool = true) -> [DayTimeline.BriefLine] {
        DayTimeline.briefLines(calendar: nil, mail: mailReady.map { (ready: $0, needing: inbox) },
                               texts: textsReady.map { (ready: $0, needing: chats) }, textsNeedAccess: access,
                               mailOverview: overviews ? "Mostly event updates" : nil,
                               textsOverview: overviews ? "Mostly dinner plans" : nil, soon: .unknown)
    }
    let glance = BriefV.tilesGlance(rows(mailReady: true, textsReady: true), mailProse: "  " + prose + "\n")
    check(glance.map(\.leading) == ["Mail", "Texts"] && glance.map(\.id) == ["glance-MAIL", "glance-TEXTS"],
          "the default view shows MAIL then TEXTS, and no other row: \(glance.map(\.leading))")
    check(glance.first?.text == prose && glance.allSatisfy { !$0.muted && !$0.paragraph },
          "MAIL shows the written inbox summary, as a short line the row style cuts to two")
    check(glance.last?.text == BriefV.textsRowOverview(overview: "Mostly dinner plans", people: BriefV.textsWaiting(chats))
            && !glance.last!.text.contains("dinner?"),
          "TEXTS is the regular overview row and never what anyone wrote: \(glance.last?.text ?? "")")
    let noProse = BriefV.tilesGlance(rows(mailReady: true, textsReady: true), mailProse: " ")
    check(noProse.first?.text == BriefV.mailRow(overview: "Mostly event updates", needing: inbox),
          "without a written summary MAIL is the overview row: \(noProse.first?.text ?? "")")
    let older = BriefV.tilesGlance(rows(mailReady: true, textsReady: true, overviews: false), mailProse: nil)
    check(older.count == 2 && older.allSatisfy { !$0.text.isEmpty && !$0.muted },
          "an older service with no overviews still gets a MAIL and TEXTS line: \(older.map(\.text))")
    let unread = BriefV.tilesGlance(rows(mailReady: nil, textsReady: false), mailProse: prose)
    check(unread.map(\.text) == ["Mail hasn't been checked yet", "Messages haven't been checked yet"]
            && unread.allSatisfy(\.muted),
          "a source not read yet is one dim line, never an old summary: \(unread.map(\.text))")
    let diskAccessTile: String = {
        let v = ProcessInfo.processInfo.operatingSystemVersion
        return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
            ? "Files & Folders" : "Full Disk Access"
    }()
    check(BriefV.tilesGlance(rows(mailReady: true, textsReady: true, access: true), mailProse: nil).last?.text
            == "Texts need \(diskAccessTile)", "TEXTS says when it needs \(diskAccessTile)")

    // Keyboard order wraps; each tile has its own digit.
    check(BriefV.tileMoved(BriefTile.today, -1) == .events && BriefV.tileMoved(BriefTile.events, 1) == .today && BriefV.tileMoved(BriefTile.mail, 1) == .messages,
          "arrow keys wrap around the four tiles")
    check(BriefTile.allCases.map { BriefV.tileShortcut($0) } == ["1", "2", "3", "4"]
            && BriefTile.allCases.map { BriefV.tileTitle($0) } == ["Today", "Mail", "Messages", "Events"],
          "tiles in order with 1–4")

    // Unread sources: why, and the setting that fixes it, never an all-clear.
    let calendarOff = SourceAccess(source: "calendar", ready: false, state: "unavailable", blocked: "calendar_access")
    let eventsOff = BriefV.tilesEventsDetail(today: [], unsynced: true, soon: nil, when: BriefFns.whenBlank, access: calendarOff)
    check(eventsOff.lines.first?.text == "Harbor can't see your calendar yet" && eventsOff.action == BriefDetail.calendarsAccess,
          "Events says the calendar can't be read and opens its setting")
    check(BriefV.tilesEventsDetail(today: [], unsynced: true, soon: nil, when: BriefFns.whenBlank).lines.first?.text == "Reading your calendar…",
          "with no reason known, Events says it's reading")
    let remindersOff = SourceAccess(source: "reminders", ready: false, blocked: "reminders_access")
    let noTodos = BriefV.tilesTodayDetail([], now: now, dayStart: dayStart, clock: BriefFns.clockBlank, reminders: remindersOff)
    check(noTodos.lines.first?.text == "Harbor can't see your reminders yet" && noTodos.action == BriefDetail.remindersAccess,
          "Today never says \"Nothing to do\" while Reminders is unread")
    let someTodos = BriefV.tilesTodayDetail([BriefTodo(id: "a", title: "Essay", due: now + 60)], now: now, dayStart: dayStart,
                                           clock: BriefFns.clockBlank, reminders: remindersOff)
    check(someTodos.lines.last?.text == "Harbor can't see your reminders yet" && someTodos.action == BriefDetail.remindersAccess,
          "a Today list from what was read says Reminders is missing")
    check(BriefV.tilesEmptyTop(unread: []) == "Nothing needs you right now"
          && BriefV.tilesEmptyTop(unread: ["calendar", "email"]) == "Harbor can't see your calendar and mail yet.",
          "the Top 3's empty line names what wasn't read")
    let mailClosed = BriefV.detailMail(needing: [], ready: false, access: SourceAccess(source: "email", ready: false, blocked: "mail_closed"))
    check(mailClosed.lines.first?.text == "Harbor reads Mail while Mail is open" && mailClosed.action == BriefDetail.fullDiskAccess,
          "Mail closed says so and offers Full Disk Access")
    check(BriefV.detailTexts(needing: [], ready: false, access: SourceAccess(source: "messages", ready: false, state: "syncing"),
                            age: BriefFns.ageBlank).lines.first?.text == "Reading your texts…", "texts being read say so")
    check(BriefV.detailCalendar(allDay: ["🎂"], events: [(title: "1:1", start: now, end: nil)], unsynced: false, clock: BriefFns.clockNine)
            .lines.map(\.text) == ["🎂", "1:1"], "calendar details keep letterless titles")
    firstDayChecks(check)
    briefPlateChecks(check)
}

/// The first launch day: what Harbor does and when, the summary times when none
/// came yet, and the fix links for a Google sign-in and Contacts.
func firstDayChecks(_ check: (Bool, String) -> Void) {
    let first = BriefV.composedParse("""
    Good morning — Friday, October 16. ☀️

    **🌱 How Harbor works**
    - I send a summary at 8 AM and 8 PM, ask how your day went after 5 PM, and learn a routine once I've seen it in three different weeks.

    **🧭 Keeping in mind**
    - One
    - Two
    - Three
    - Four
    - Five
    - Six

    **📅 Today**
    - Nothing on your calendar.
    """)
    check(BriefV.composedIntro(first) == ["I send a summary at 8 AM and 8 PM, ask how your day went after 5 PM, and learn a routine once I've seen it in three different weeks."]
          && BriefV.composedKeeping(first).count == 6, "the first day's How Harbor works section is its own: \(first.sections.map(\.kind))")
    let short = BriefV.composedInMind(BriefV.composedKeeping(first), showAll: false)
    check(short.shown == ["One", "Two", "Three", "Four"] && short.more == 2, "Keeping in mind shows four, then Show all")
    check(BriefV.composedInMind(BriefV.composedKeeping(first), showAll: true) == (BriefV.composedKeeping(first), 0)
          && BriefV.composedInMind(["One"], showAll: false) == (["One"], 0), "Show all shows every line; a short list has no Show all")

    let schedule = BriefV.scheduleParse(["times": ["morning": 8, "evening": 20], "first_brief_building": true])
    check(schedule == BriefSchedule(morning: 8, evening: 20, buildingFirst: true), "schedule parses: \(String(describing: schedule))")
    check(BriefV.scheduleParse(["times": ["morning": 8, "evening": 20]])?.buildingFirst == false
          && BriefV.scheduleParse(["times": ["morning": 14, "evening": 20]]) == nil && BriefV.scheduleParse(nil) == nil,
          "an older service says nothing about the first Brief; an hour outside its half is refused")
    let times = BriefSchedule(morning: 7, evening: 18)
    check(BriefV.scheduleNoSummaryLine(times, hour: 5) == "Today's summary arrives at 7 AM · or press Refresh"
          && BriefV.scheduleNoSummaryLine(times, hour: 12) == "Summaries arrive at 7 AM and 6 PM · or press Refresh"
          && BriefV.scheduleNoSummaryLine(times, hour: 5, locale: Locale(identifier: "en_GB")) == "Today's summary arrives at 07:00 · or press Refresh",
          "no summary yet: the real times, never a guess")
    check(BriefV.detailTexts(needing: [], ready: true, summary: nil, noSummary: BriefV.scheduleNoSummaryLine(times, hour: 5), age: BriefFns.ageBlank)
            .lines.first?.text == "Today's summary arrives at 7 AM · or press Refresh", "the TEXTS list names the time")

    // A Google account whose sign-in must be redone: the mail list links to Settings > Privacy.
    let row = SourceAccess(source: "email", ready: true)
    let reconnect = SourceAccess.mail(row, readBy: ["me@gmail.com"], unchecked: UncheckedMail(reconnect: ["work@gmail.com"]))
    let syncing = SourceAccess.mail(row, readBy: ["me@gmail.com"], unchecked: UncheckedMail(syncing: ["work@gmail.com"]))
    check(BriefV.accessFixLink(reconnect) == BriefDetail.googleSettings && BriefV.accessFixLink(syncing) == nil
          && BriefV.accessFixLink(SourceAccess(source: "calendar", ready: false, blocked: "calendar_access")) == BriefDetail.calendarsAccess,
          "only a sign-in to redo links to Settings > Privacy; System Settings links stay as they were")
    let partly = BriefV.detailMail(needing: [BriefNeed(title: "Lunch?", sender: "Sam", person: true)], ready: true,
                                  summary: [], access: reconnect)
    check(partly.lines.first?.text == "Couldn't check work@gmail.com" && partly.action == BriefDetail.googleSettings
          && partly.lines.contains { $0.text == "Sam · Lunch?" }, "partly read mail: what was read, and the way to reconnect")
    check(BriefV.detailMail(needing: [], ready: true, summary: [], access: syncing).action == nil,
          "a check still running has nothing to fix")
    // Mail.app is the fallback that can check those accounts: when it couldn't read, its reason joins the tooltip.
    let closedRow = SourceAccess(source: "email", ready: false, state: "unavailable", reason: "Mail is closed.")
    let withFallback = SourceAccess.mail(closedRow, readBy: [], unchecked: UncheckedMail(reconnect: ["work@gmail.com"]))
    check(withFallback.reason == reconnect.reason + " Mail on this Mac: Mail is closed."
          && withFallback.headline == reconnect.headline && BriefV.accessFixLink(withFallback) == BriefV.accessFixLink(reconnect),
          "Mail.app's reason is added to the Google detail; headline and fix are unchanged")
    check(SourceAccess.mail(SourceAccess(source: "email", ready: false, state: "syncing", reason: "Reading Mail…"),
                            readBy: [], unchecked: UncheckedMail(reconnect: ["work@gmail.com"])).reason == reconnect.reason
          && SourceAccess.mail(SourceAccess(source: "email", ready: false, state: "unavailable"),
                               readBy: [], unchecked: UncheckedMail(reconnect: ["work@gmail.com"])).reason == reconnect.reason,
          "a syncing row or one with no reason adds nothing")

    // Contacts turned down: one row like the other sources, with its setting.
    check(BriefV.accessContacts(denied: false, enabled: true) == nil && BriefV.accessContacts(denied: true, enabled: false) == nil,
          "no Contacts row before macOS said no, or with Contacts off in Harbor")
    let contacts = BriefV.accessContacts(denied: true, enabled: true)
    check(contacts?.headline == "Harbor can't see your contacts yet" && contacts.map { BriefV.accessFixLink($0) } == BriefDetail.contactsAccess
          && contacts?.detail.contains("names, not numbers") == true && contacts.map { BriefV.accessSymbol($0) } == "person.crop.circle",
          "Contacts denied: why, and the Contacts setting")
    // Contacts isn't asked in setup: while macOS never asked and your texts show
    // numbers, the row asks for it; Contacts off in Harbor still shows nothing.
    let unasked = BriefV.accessContacts(denied: false, enabled: true, textsWithoutNames: true)
    check(unasked.map { BriefV.accessFixLink($0) } == BriefDetail.contactsAccess && unasked?.detail.contains("show names") == true
          && BriefV.accessContacts(denied: false, enabled: false, textsWithoutNames: true) == nil,
          "Contacts never asked, texts read: the row offers it")
}

/// R6: the Brief's two zones, and its "On your plate" list in one urgency order.
func briefPlateChecks(_ check: (Bool, String) -> Void) {
    let day0: Double = 1_700_000_000, now = day0 + 10 * 3600
    let end = day0 + 86400, tomorrowEnd = day0 + 2 * 86400
    func urgency(_ entry: BriefPlate.Entry) -> BriefPlate.Urgency {
        BriefV.plateUrgency(entry, now: now, dayStart: day0, todayEnd: end, tomorrowEnd: tomorrowEnd)
    }
    check(urgency(.init(key: "a", title: "A", due: now - 60)) == .overdue, "past its time: overdue")
    check(urgency(.init(key: "a", title: "A", due: day0, allDay: true)) == .today, "all-day today is today, not overdue")
    check(urgency(.init(key: "a", title: "A", due: day0 - 86400, allDay: true)) == .overdue, "all-day yesterday is overdue")
    check(urgency(.init(key: "a", title: "A", due: now + 3600, overdue: true)) == .overdue, "the service's overdue wins")
    check(urgency(.init(key: "a", title: "A", due: end + 60)) == .tomorrow, "tomorrow")
    check(urgency(.init(key: "a", title: "A", due: tomorrowEnd + 60)) == .later, "later")
    check(urgency(.init(key: "a", title: "A", due: nil)) == .undated, "undated")
    check(urgency(.init(key: "a", title: "A", due: now - 60, done: true)) == .done, "done goes last")
    let ordered = BriefV.plateOrder([
        .init(key: "undated", title: "Zed", due: nil),
        .init(key: "b-today", title: "Beta", due: now + 7200),
        .init(key: "a-today", title: "Alpha", due: now + 7200),
        .init(key: "early", title: "Early", due: now + 600),
        .init(key: "late", title: "Late", due: now - 3600),
        .init(key: "done", title: "Done", due: now - 7200, done: true),
        .init(key: "tom", title: "Tom", due: end + 60),
    ], now: now, dayStart: day0, todayEnd: end, tomorrowEnd: tomorrowEnd)
    check(ordered.map(\.key) == ["late", "early", "a-today", "b-today", "tom", "undated", "done"],
          "overdue, today by time then title, tomorrow, undated, done: \(ordered.map(\.key))")
    check(BriefV.plateMoreParts(hiddenTodos: 3, hiddenSchool: 5) == ["+3 to-dos", "+5 in Study"], "both parts")
    check(BriefV.plateMoreParts(hiddenTodos: 1, hiddenSchool: 0) == ["+1 to-do"], "one to-do, no Study part")
    check(BriefV.plateMoreParts(hiddenTodos: 0, hiddenSchool: 0).isEmpty, "nothing hidden, no line")
    check(!BriefV.plateSideBySide(width: 596, textScale: 1), "the 640 pt panel (596 pt of content) stacks the zones")
    check(BriefV.plateSideBySide(width: 796, textScale: 1), "the 840 pt wide panel puts them side by side")
    check(BriefV.plateSideBySide(width: 796, textScale: 1.3) && !BriefV.plateSideBySide(width: 700, textScale: 1.3),
          "larger text needs more room before the zones sit side by side")
    check(BriefV.plateShown(sideBySide: true) == 5 && BriefV.plateShown(sideBySide: false) == 2,
          "five rows side by side, two stacked, before Show all")
    check(BriefV.plateHeading("NEEDS YOU", count: 4) == "NEEDS YOU · 4" && BriefV.plateHeading("NEEDS YOU", count: 0) == "NEEDS YOU",
          "a zone heading counts only when there is something")
    briefWordingChecks(check)
}

/// B1 to B4: who a row is from, a quote that repeats its title, the calendar
/// line, and a course code in brackets.
func briefWordingChecks(_ check: (Bool, String) -> Void) {
    // B1: an unnamed group lost its "Group" word on the way; a group with no name left "in" bare.
    check(BriefV.plateWho("Sam Rivera in of 3 (Dana, Lee, Sam Rivera)") == "Sam Rivera in a group of 3 (Dana, Lee, Sam Rivera)",
          "an unnamed group reads as a group of 3: \(BriefV.plateWho("Sam Rivera in of 3 (Dana, Lee, Sam Rivera)"))")
    check(BriefV.plateWho("of 4 (Dana, Lee, Sam, Jo)") == "A group of 4 (Dana, Lee, Sam, Jo)", "the group alone")
    check(BriefV.plateWho("Dana Okafor in ") == "Dana Okafor" && BriefV.plateWho("Dana Okafor in") == "Dana Okafor",
          "no group name: the in clause goes, not a hole")
    check(BriefV.plateWho("Dana Okafor in Study Buddies") == "Dana Okafor in Study Buddies", "a named group stays")
    check(BriefV.plateWho("Dana Okafor in Group \"Study Buddies\"") == "Dana Okafor in Study Buddies", "a leftover Group word goes")
    check(BriefV.plateWho("Sam Rivera") == "Sam Rivera" && BriefV.plateWho("") == "", "a person stays as sent")
    check(BriefV.plateWho("Office of 3 (Main)") == "Office of 3 (Main)", "a name with \"of\" in it is left alone")
    // B3: the quote under a to-do only when it says more than the title.
    check(BriefV.plateQuoteRepeats("finish the CS 101 lab writeup!", title: "Finish the CS 101 lab writeup"),
          "the same words, case and punctuation aside")
    check(BriefV.plateQuoteRepeats("\"Midterm review\"", title: "Midterm review"), "quote marks aside")
    check(BriefV.plateQuoteRepeats("midterm review", title: "Midterm review, QNT 210"), "the title holds the quote")
    check(BriefV.plateQuoteRepeats("do the midterm review", title: "Midterm review"), "two words more")
    check(!BriefV.plateQuoteRepeats("can you send the midterm review slides by Friday?", title: "Midterm review"),
          "a quote that says more stays")
    check(!BriefV.plateQuoteRepeats("let's talk tmrw", title: "Call Jo"), "a different quote stays")
    check(BriefV.plateQuoteRepeats("", title: "Call Jo"), "no quote, nothing to show")
    // B2: the calendar line reads the same day the cards do.
    check(BriefV.plateCalendarLine(upcoming: [], allDay: [], earlierToday: 0, calendarUnread: false) == "Nothing on your calendar today",
          "nothing on today at all")
    check(BriefV.plateCalendarLine(upcoming: [], allDay: [], earlierToday: 2, calendarUnread: false) == "Nothing left on your calendar today",
          "everything today has ended")
    check(BriefV.plateCalendarLine(upcoming: [], allDay: ["Career fair"], earlierToday: 0, calendarUnread: false) == "All day: Career fair",
          "an all-day event is named, not \"nothing\"")
    check(BriefV.plateCalendarLine(upcoming: ["9 AM Lab", "1 PM Lecture", "3 PM Club"], allDay: ["Career fair"],
                                  earlierToday: 0, calendarUnread: false) == "All day: Career fair · 9 AM Lab · 1 PM Lecture",
          "all-day first, three at most")
    check(BriefV.plateCalendarLine(upcoming: [], allDay: [], earlierToday: 0, calendarUnread: true) == "Harbor can't see your calendar yet",
          "an unread calendar is never an all-clear")
    for line in [BriefV.plateCalendarLine(upcoming: [], allDay: [], earlierToday: 0, calendarUnread: false),
                 BriefV.plateCalendarLine(upcoming: [], allDay: [], earlierToday: 3, calendarUnread: false)] {
        check(!line.contains("else"), "never \"else\" with nothing above it: \(line)")
    }
    // B4: a course code in brackets after a to-do's title goes where the course shows.
    check(BriefV.plateSplitCourse("Chapter 4 reading [CS 101]") == ("Chapter 4 reading", "CS 101"), "square brackets")
    check(BriefV.plateSplitCourse("Readings (QNT 210)") == ("Readings", "QNT 210"), "round brackets")
    check(BriefV.plateSplitCourse("Lab writeup [CS101]") == ("Lab writeup", "CS101"), "a code in one word")
    check(BriefV.plateSplitCourse("Dinner (with Sam)") == ("Dinner (with Sam)", ""), "an ordinary aside stays")
    check(BriefV.plateSplitCourse("Call back (2 PM)") == ("Call back (2 PM)", ""), "a time stays")
    check(BriefV.plateSplitCourse("[CS 101]") == ("[CS 101]", ""), "a code alone stays the title")
    // Option 2: READY FOR YOU's tags say what Harbor did, from what the item really is.
    check(BriefV.readyCardTag(method: "email_reply", hasDraft: true) == "DRAFTED"
          && BriefV.readyCardTag(method: "text_reply", hasDraft: false) == "DRAFTED", "a reply Harbor wrote is DRAFTED")
    check(BriefV.readyCardTag(method: "block_time", hasDraft: false) == "FREE TIME", "a free hour it found")
    check(BriefV.readyCardTag(method: "undo_add", hasDraft: false) == "ADDED" && BriefV.readyCardTag(method: "group", hasDraft: false) == "ADDED",
          "what it added by itself, alone or grouped")
    check(BriefV.readyCardTag(method: "reminder", hasDraft: false) == "SPOTTED"
          && BriefV.readyCardTag(method: "calendar_event", hasDraft: false) == "SPOTTED"
          && BriefV.readyCardTag(method: "", hasDraft: false) == "SPOTTED", "anything else it spotted")
    check(BriefV.readyCardTag(method: "read", hasDraft: true) == "DRAFTED", "a card that carries a draft")
    // A reply says what it answers: one line above the draft, and the row's muted line.
    check(BriefV.readyContextLine("Community meeting —\n  “Can you come Thursday?”") == "Community meeting — “Can you come Thursday?”",
          "the context is one line")
    check(BriefV.readyContextLine("  \n ") == nil, "no context from an older service: nothing shown")
    check(BriefV.readyContextSpoken("Weekend plans") == "They wrote: Weekend plans", "VoiceOver hears what they wrote")
    check(BriefV.readyRowDetail(context: "Weekend plans", sendsDraft: true, otherwise: "I've drafted a reply") == "Weekend plans"
          && BriefV.readyRowDetail(context: "", sendsDraft: true, otherwise: "I've drafted a reply") == "I've drafted a reply"
          && BriefV.readyRowDetail(context: "Weekend plans", sendsDraft: false, otherwise: "Add it?") == "Add it?",
          "a reply row shows what it answers; anything else keeps its line")
    check(BriefV.readyStudyTag(id: "ready:qa:quiz3", opensMaterial: true) == "QUIZ MADE", "Study made a quiz")
    check(BriefV.readyStudyTag(id: "ready:qa:pa3", opensMaterial: false) == "SLIDES", "Study found the slides")
    check(BriefV.readyStudyTag(id: "weak:qa:pointers", opensMaterial: false) == "WEAK SPOT", "a topic to look at again")
    dueSoonChecks(check)
    check(BriefReady.foundTag == "FOUND", "found in mail")
    check(BriefV.readyRowsShown(sideBySide: true) == 3 && BriefV.readyRowsShown(sideBySide: false) == 3, "rows before Show all")
    check(BriefV.readySource(read: 49, at: "10:24 AM") == "from 49 emails and texts · 10:24 AM", "what it read and when")
    check(BriefV.readySource(read: 1, at: "") == "from 1 email and texts" && BriefV.readySource(read: 0, at: "9 AM") == nil,
          "one email; nothing read, no line")
    check(BriefV.readySourceShort(read: 49, at: "10:24 AM") == "49 read · 10:24 AM"
          && BriefV.readySourceShort(read: 3, at: "") == "3 read" && BriefV.readySourceShort(read: 0, at: "9 AM") == nil,
          "the short read line keeps the time")
    check(BriefV.readySourceForms(read: 49, at: "10:24 AM", sideBySide: true)
          == ["from 49 emails and texts · 10:24 AM", "49 read · 10:24 AM"], "side by side: the sentence, then the short form")
    check(BriefV.readySourceForms(read: 49, at: "10:24 AM", sideBySide: false) == ["from 49 emails and texts · 10:24 AM"],
          "stacked: the sentence only")
    check(BriefV.readySourceForms(read: 0, at: "10:24 AM", sideBySide: true).isEmpty, "nothing read: no line")
    check(BriefV.readyTagColumn(["FOUND", "QUIZ MADE"], charWidth: 6) == 66 && BriefV.readyTagColumn(["FOUND"], charWidth: 5.5) == 40,
          "the tag column fits the widest tag shown")
    check(BriefV.readyTagColumn([], charWidth: 6) == 12, "no tags: just the padding")
    check(BriefV.readyEmptyLine(read: 49, at: "10:24 AM", actingToday: 1)
          == "Nothing needs you yet. Harbor checked 49 emails and texts at 10:24 AM · Acting for you · 1 today",
          "the one line with nothing ready, acting on")
    check(BriefV.readyEmptyLine(read: 3, at: "", actingToday: nil) == "Nothing needs you yet. Harbor checked 3 emails and texts",
          "acting off or unknown: not mentioned")
    check(BriefV.readyDraftQuote("Hi Dana,\n\nYes, Tuesday works.\n\nBest,\nAlex") == "“Hi Dana, Yes, Tuesday works. Best, Alex”",
          "a draft as one quoted line")
    check(BriefV.readyDraftQuote(" \n ") == nil, "no draft, no quote")
    check(BriefV.readyDraftQuote("Hi Dana,\n\nYes, Tuesday works.\n\nDrafted with Harbor, an AI assistant.")
          == "“Hi Dana, Yes, Tuesday works.”", "the drafted-by-Harbor line is not quoted")
    check(BriefV.readyDraftQuote("  drafted with harbor, an ai assistant  ") == nil, "the line alone is no quote")
    check(BriefV.readyIsMailDraftMark("Drafted with Harbor, an AI assistant") && !BriefV.readyIsMailDraftMark("Drafted with Harbor today"),
          "only the whole line is the mark")
    check(BriefV.readyIsMailDraftMark("Drafted\u{00A0}with\u{202F}Harbor,\u{2009}an  AI\u{2007}assistant.")
          && BriefV.readyIsMailDraftMark("\u{200B}Drafted with Harbor,\u{00A0}\u{00A0}an AI assistant\u{FEFF}"),
          "odd spaces and runs of spaces inside the mark still match")
    // YOUR LISTS' headings and short lists.
    check(BriefV.listsSchoolHeading(dueToday: 1, total: 4) == "SCHOOL · 1 DUE TODAY", "school due today")
    check(BriefV.listsSchoolHeading(dueToday: 0, total: 4) == "SCHOOL · 4", "nothing due today: how many")
    check(BriefV.listsAttentionHeading(replies: 2, total: 6) == "NEEDS ATTENTION · 2 REPLIES"
          && BriefV.listsAttentionHeading(replies: 1, total: 6) == "NEEDS ATTENTION · 1 REPLY", "replies owed")
    check(BriefV.listsAttentionHeading(replies: 0, total: 3) == "NEEDS ATTENTION · 3", "no reply owed: how many")
    let day0: Double = 1_700_000_000
    check(BriefV.listsDueToday([day0 + 3600, day0 + 90_000, nil, .infinity], dayStart: day0, dayEnd: day0 + 86_400) == 1,
          "only today's due times count")
    check(BriefV.listsDueWord("Tomorrow") == "Tmrw" && BriefV.listsDueWord("Tomorrow 5 PM") == "Tmrw 5 PM"
          && BriefV.listsDueWord(" 5:30 PM ") == "5:30 PM" && BriefV.listsDueWord("Overdue · 1 day") == "Overdue · 1 day",
          "the due word, short")
    check(BriefV.listsTodosShown(sideBySide: true) == 3 && BriefV.listsTodosShown(sideBySide: false) == 2
          && BriefV.listsSchoolShown(sideBySide: true) == 3 && BriefLists.threadsShown == 4, "rows before All n")
}


/// READY FOR YOU's due rows and the school link rule (StudyLinkRule, mirroring
/// service/study/plan.py `link`). Invented addresses only.
func dueSoonChecks(_ check: (Bool, String) -> Void) {
    check(BriefV.readyDueTag(day: "today") == "DUE TODAY" && BriefV.readyDueTag(day: "tomorrow") == "DUE TMRW"
          && BriefV.readyDueTag(day: "friday") == nil && BriefV.readyDueTag(day: "") == nil, "due tags: today, tomorrow, nothing else")
    check(BriefV.readyTagColumn(["DUE TODAY", "DUE TMRW", "SLIDES"], charWidth: 6) == BriefV.readyTagColumn(["QUIZ MADE"], charWidth: 6),
          "DUE TODAY is no wider than QUIZ MADE")
    // The four cases, and the kinds.
    check(BriefV.readyDueMaterial(id: "m1", kind: "guide", scope: "assignment", canMake: true) == .open(id: "m1", label: "Open guide"),
          "url + assignment guide: Open guide")
    check(BriefV.readyDueMaterial(id: "m2", kind: "guide", scope: "course", canMake: true) == .courseGuide(id: "m2"),
          "url + course guide: Course guide")
    check(BriefV.readyDueMaterial(id: nil, kind: "", scope: "", canMake: true) == .makeGuide, "no guide: Make a guide")
    check(BriefV.readyDueMaterial(id: nil, kind: "", scope: "", canMake: false) == .none, "no guide, Study can't make one: no button")
    check(BriefV.readyDueMaterial(id: "m3", kind: "lesson", scope: "assignment", canMake: false) == .open(id: "m3", label: "Open lesson")
          && BriefV.readyDueMaterial(id: "m4", kind: "flashcards", scope: "assignment", canMake: false) == .open(id: "m4", label: "Open cards")
          && BriefV.readyDueMaterial(id: "m5", kind: "quiz", scope: "assignment", canMake: false) == .open(id: "m5", label: "Open quiz"),
          "lesson, cards, quiz")
    check(BriefV.readyDueMaterial(id: "m6", kind: "flashcards", scope: "course", canMake: true) == .makeGuide
          && BriefV.readyDueMaterial(id: "", kind: "guide", scope: "assignment", canMake: true) == .makeGuide
          && BriefV.readyDueMaterial(id: "m7", kind: "poster", scope: "assignment", canMake: false) == .none,
          "a course's cards, an empty id or an unknown kind open nothing")
    check(BriefV.readyDueLink(urlKind: "assignment")?.label == "Open ↗"
          && BriefV.readyDueLink(urlKind: "quiz_page")?.label == "Open quiz page ↗"
          && BriefV.readyDueLink(urlKind: "quiz_page")?.help == "Opens the quiz's page. It does not start it."
          && BriefV.readyDueLink(urlKind: nil) == nil && BriefV.readyDueLink(urlKind: "attempt") == nil, "link labels by kind")

    // The rule, table-driven: (address, kind or nil when refused).
    let table: [(String, String?)] = [
        ("https://canvas.example.edu/courses/12/assignments/34", "assignment"),
        ("https://canvas.example.edu/courses/12/assignments/34/", "assignment"),
        ("https://CANVAS.Example.edu/courses/12/assignments/34", "assignment"),
        ("https://canvas.example.edu/courses/12/assignments/34?module_item_id=56", "assignment"),
        ("https://canvas.example.edu/courses/12/quizzes/78", "quiz_page"),
        ("https://canvas.example.edu/courses/12/quizzes/78/", "quiz_page"),
        ("https://canvas.example.edu/courses/12/quizzes/78/take", nil),
        ("https://canvas.example.edu/courses/12/quizzes/78/Take/", nil),
        ("https://canvas.example.edu/courses/12/quizzes/78/take?user_id=1", nil),
        ("https://canvas.example.edu/courses/12/quizzes/78?preview=1", nil),
        ("https://canvas.example.edu/courses/12/quizzes/78/history?quiz_submission_id=9", nil),
        ("https://canvas.example.edu/courses/12/quizzes/78/attempts/2", nil),
        ("https://canvas.example.edu/courses/12/quizzes/78/start", nil),
        ("https://canvas.example.edu/courses/12/assignments/34/submissions/new", nil),
        ("https://canvas.example.edu/courses/12/gradebook/speed_grader?assignment_id=34", nil),
        ("https://canvas.example.edu/courses/12/external_tools/90", nil),
        ("https://canvas.example.edu/courses/12/assignments/34?display=lti_launch", nil),
        ("https://canvas.example.edu/login/oauth2/auth", nil),
        ("https://canvas.example.edu/logout", nil),
        ("https://canvas.example.edu/courses/12/assignments/34?token=abc", nil),
        ("https://canvas.example.edu/courses/12/assignments/34#comments", nil),
        ("https://canvas.example.edu/courses/12/%2574ake", nil),
        ("https://canvas.example.edu:8443/courses/12/assignments/34", nil),
        ("https://student:pw@canvas.example.edu/courses/12/assignments/34", nil),
        ("https://student@canvas.example.edu/courses/12/assignments/34", nil),
        ("http://canvas.example.edu/courses/12/assignments/34", nil),
        ("HTTPS://canvas.example.edu/courses/12/assignments/34", nil),
        ("javascript:alert(1)", nil),
        ("https://canvas.xn--exmple-cua.edu/courses/12/assignments/34", nil),
        ("https://canvas.example.edu/courses/12/assignments/34 x", nil),
        ("https://canvas.example.edu/courses/12/assignments/34\tx", nil),
        ("https://canvas.example.edu/courses/12/assignments/caf\u{e9}", nil),
        ("https://canvas%2eexample.edu/courses/12/assignments/34", nil),
        ("https://canvas.example.edu\\@evil.example.com/courses/12", nil),
        ("", nil),
        ("https://canvas.example.edu", "assignment"),
        ("https://canvas.example.edu:/courses/1", "assignment"),
        ("https://canvas.example.edu:443/courses/1", nil),
        ("https://[::1]/courses/1", "assignment"),
        ("https://canvas.example.edu/a{b}|c^d`e\"f<g>h[1]", "assignment"),
        ("https://canvas.example.edu/x?a[]=1&b=[2]", "assignment"),
        ("https://canvas.example.edu/a%20b", "assignment"),
        ("https://canvas.example.edu/a%zz", nil),
        ("https://canvas.example.edu/%FF", "assignment"),
        ("https://canvas.example.edu/x%25y", nil),
        ("https://canvas.example.edu/x?y=%25", nil),
        ("https://canvas.example.edu/x%2Fquizzes", "quiz_page"),
        ("https://canvas.example.edu/x%2Ftake", nil),
        ("https://canvas.example.edu/%2e%2e/x", "assignment"),
        ("https://canvas.example.edu/x?a=b&&c&=x&d", "assignment"),
        ("https://canvas.example.edu/x?%74oken=1", nil),
        ("https://canvas.example.edu/x?a=%74ake", nil),
        ("https://canvas.example.edu/x?Api-Key=1", nil),
        ("https://canvas.example.edu/x?next=/quizzes/1", "assignment"),
        ("https://canvas.example.edu/submissions//new", nil),
        ("https://canvas.example.edu/ta-ke", nil),
        ("https://canvas.example.edu/x;take", nil),
        ("https://canvas.example.edu/Exams", "quiz_page"),
        ("https://@canvas.example.edu/x", nil),
        ("https://:@canvas.example.edu/x", nil),
        ("https:///x", nil),
        ("https://?x", nil),
        ("https://a_b.example.edu/x", "assignment"),
        ("https://CANVAS.XN--b.example.edu/x", nil),
    ]
    for (raw, kind) in table {
        let got: String? = vector("StudyLinkRule.check", ["raw": raw], StudyLinkRule.check(raw))?.kind
        check(got == kind, "link rule: \(raw) gives \(got ?? "refused"), wanted \(kind ?? "refused")")
    }

    // Decoding: a refused or unknown-kind url is dropped; a row for another day is dropped.
    let json = #"""
    {"due_soon": [
      {"id": "a1", "title": "Homework 5", "day": "today", "url": "https://canvas.example.edu/courses/105/assignments/5005",
       "url_kind": "assignment", "material": {"id": "m9", "kind": "guide", "scope": "assignment", "title": "HW5 guide"}},
      {"id": "a2", "title": "Quiz 2", "day": "tomorrow", "url": "https://canvas.example.edu/courses/105/quizzes/22/take",
       "url_kind": "quiz_page", "material": {"id": "m8", "kind": "guide", "scope": "elsewhere"}},
      {"id": "a3", "title": "Lab 1", "day": "today", "url": "https://canvas.example.edu/courses/105/assignments/11",
       "url_kind": "launch_page", "material": null},
      {"id": "a4", "title": "Old", "day": "monday"}
    ], "due_soon_more": 2}
    """#
    let summary = vector("StudyDaySummary.decode", ["json": json], try? JSONDecoder().decode(StudyDaySummary.self, from: Data(json.utf8)))
    let soon = summary?.dueSoon ?? []
    check(soon.map(\.id) == ["a1", "a2", "a3"] && summary?.dueSoonMore == 2, "due_soon decodes, another day dropped")
    check(soon.first?.url == "https://canvas.example.edu/courses/105/assignments/5005" && soon.first?.urlKind == "assignment"
          && soon.first?.material?.id == "m9", "a good link and its guide")
    check(soon.count > 2 && soon[1].url == nil && soon[1].urlKind == nil && soon[1].material == nil,
          "an attempt url and an unknown scope are dropped on the client")
    check(soon.count > 2 && soon[2].url == nil, "an unknown url kind gives no link")
    let old = vector("StudyDaySummary.decode", ["json": #"{"line": "x"}"#], try? JSONDecoder().decode(StudyDaySummary.self, from: Data(#"{"line": "x"}"#.utf8)))
    check(old?.dueSoon == [] && old?.dueSoonMore == 0, "an older service: no due rows")
}

// MARK: - Linux vectors
// Each wrapper records one call for the Linux port (tests/LinuxVectors.swift) and returns its answer.
// A closure argument is recorded by name; tests/test_linux_brief_summary.py supplies the same-named function.

struct BriefTimeFn {
    let name: String
    let call: (Double) -> String
    init(_ name: String, _ call: @escaping (Double) -> String) { self.name = name; self.call = call }
}

struct BriefItemFn {
    let name: String
    let call: (UpcomingItem) -> String
    init(_ name: String, _ call: @escaping (UpcomingItem) -> String) { self.name = name; self.call = call }
}

enum BriefFns {
    static func clockHours(dayStart: Double, hour: Double) -> BriefTimeFn {
        BriefTimeFn("clock_hours") { String(Int(($0 - dayStart) / hour)) }
    }
    static let clockBlank = BriefTimeFn("clock_blank") { _ in "" }
    static let clockNine = BriefTimeFn("clock_nine") { _ in "9" }
    static func ageNow(_ now: Double) -> BriefTimeFn { BriefTimeFn("age_now") { BriefTexts.age($0, now: now) } }
    static let ageOneHour = BriefTimeFn("age_1h") { _ in "1h" }
    static let ageBlank = BriefTimeFn("age_blank") { _ in "" }
    static let whenSunLater = BriefItemFn("when_sun_later") { $0.allDay ? "Sun" : "later" }
    static let whenBlank = BriefItemFn("when_blank") { _ in "" }
    static let whenMon = BriefItemFn("when_mon") { _ in "Mon" }
}

enum BriefV {
    // ComposedBrief
    static func composedParse(_ text: String) -> ComposedBrief {
        vector("ComposedBrief.parse", ["text": text], ComposedBrief.parse(text))
    }
    static func composedHeader(_ line: String) -> String? {
        vector("ComposedBrief.header", ["line": line], ComposedBrief.header(line))
    }
    static func composedKind(_ header: String) -> ComposedBrief.Kind? {
        vector("ComposedBrief.kind", ["header": header], ComposedBrief.kind(header))
    }
    static func composedIsClosing(_ line: String) -> Bool {
        vector("ComposedBrief.isClosing", ["line": line], ComposedBrief.isClosing(line))
    }
    static func composedPlainLine(_ line: String) -> String {
        vector("ComposedBrief.plainLine", ["line": line], ComposedBrief.plainLine(line))
    }
    static func composedInMind(_ lines: [String], showAll: Bool) -> (shown: [String], more: Int) {
        vector("ComposedBrief.inMind", ["lines": lines, "showAll": showAll], ComposedBrief.inMind(lines, showAll: showAll))
    }
    static func composedKeeping(_ brief: ComposedBrief) -> [String] {
        vector("ComposedBrief.keeping", ["self_": brief], brief.keeping)
    }
    static func composedIntro(_ brief: ComposedBrief) -> [String] {
        vector("ComposedBrief.intro", ["self_": brief], brief.intro)
    }
    static func composedLines(_ brief: ComposedBrief, _ kind: ComposedBrief.Kind) -> [String] {
        vector("ComposedBrief.lines", ["self_": brief, "kind": kind], brief.lines(kind))
    }

    // UpcomingItem
    static func upcomingParse(_ obj: [String: Any]) -> UpcomingItem? {
        vector("UpcomingItem.parse", ["obj": obj], UpcomingItem.parse(obj))
    }
    static func upcomingParseList(_ obj: [String: Any]?) -> [UpcomingItem]? {
        vector("UpcomingItem.parseList", ["obj": obj], UpcomingItem.parseList(obj))
    }
    static func upcomingSoon(_ items: [UpcomingItem], after: Double, dayEnd: Double, limit: Int = 5) -> [UpcomingItem] {
        vector("UpcomingItem.soon", ["items": items, "after": after, "dayEnd": dayEnd, "limit": limit],
               UpcomingItem.soon(items, after: after, dayEnd: dayEnd, limit: limit))
    }
    static func upcomingIsReminder(_ item: UpcomingItem) -> Bool {
        vector("UpcomingItem.isReminder", ["self_": item], item.isReminder)
    }

    // BriefDetail
    static func detailVisible(_ detail: BriefDetail, showAll: Bool) -> [BriefDetail.Line] {
        vector("BriefDetail.visible", ["self_": detail, "showAll": showAll], detail.visible(showAll: showAll))
    }
    static func detailFoldedCount(_ detail: BriefDetail) -> Int {
        vector("BriefDetail.foldedCount", ["self_": detail], detail.foldedCount)
    }
    static func detailMoreLabel(_ hidden: Int) -> String {
        vector("BriefDetail.moreLabel", ["hidden": hidden], BriefDetail.moreLabel(hidden))
    }
    static func detailFolding(_ lines: [BriefDetail.Line], after shown: Int) -> [BriefDetail.Line] {
        vector("BriefDetail.folding", ["lines": lines, "after": shown], BriefDetail.folding(lines, after: shown))
    }
    static func detailUnread(_ access: SourceAccess, source: DayTimeline.BriefSource) -> BriefDetail {
        vector("BriefDetail.unread", ["access": access, "source": source], BriefDetail.unread(access, source: source))
    }
    static func detailCalendar(allDay: [String], events: [(title: String, start: Double, end: Double?)], unsynced: Bool,
                               clock: BriefTimeFn) -> BriefDetail {
        vector("BriefDetail.calendar", ["allDay": allDay, "events": events, "unsynced": unsynced,
                                        "clock": VectorFunction(name: clock.name)],
               BriefDetail.calendar(allDay: allDay, events: events, unsynced: unsynced, clock: clock.call))
    }
    static func detailMail(needing: [BriefNeed], ready: Bool, summary: [String]? = [], prose: String? = nil,
                           access: SourceAccess? = nil, noSummary: String = BriefDetail.noSummaryYet) -> BriefDetail {
        vector("BriefDetail.mail", ["needing": needing, "ready": ready, "summary": summary, "prose": prose,
                                    "access": access, "noSummary": noSummary],
               BriefDetail.mail(needing: needing, ready: ready, summary: summary, prose: prose, access: access, noSummary: noSummary))
    }
    static func detailTexts(needing: [BriefNeed], ready: Bool, needsAccess: Bool = false, summary: [String]? = [],
                            access: SourceAccess? = nil, noSummary: String = BriefDetail.noSummaryYet,
                            age: BriefTimeFn) -> BriefDetail {
        vector("BriefDetail.texts", ["needing": needing, "ready": ready, "needsAccess": needsAccess, "summary": summary,
                                     "access": access, "noSummary": noSummary, "age": VectorFunction(name: age.name)],
               BriefDetail.texts(needing: needing, ready: ready, needsAccess: needsAccess, summary: summary, access: access,
                                 noSummary: noSummary, age: age.call))
    }
    static func detailSoon(_ items: [UpcomingItem]?, when: BriefItemFn) -> BriefDetail {
        vector("BriefDetail.soon", ["items": items, "when": VectorFunction(name: when.name)],
               BriefDetail.soon(items, when: when.call))
    }

    // BriefSchedule
    static func scheduleParse(_ obj: [String: Any]?) -> BriefSchedule? {
        vector("BriefSchedule.parse", ["obj": obj], BriefSchedule.parse(obj))
    }
    static func scheduleNoSummaryLine(_ schedule: BriefSchedule, hour: Int, locale: Locale = HarborClock.fixedLocale) -> String {
        vector("BriefSchedule.noSummaryLine", ["self_": schedule, "hour": hour, "locale": locale],
               schedule.noSummaryLine(hour: hour, locale: locale))
    }

    // extension SourceAccess (named BriefAccess so the day_sources vectors stay apart)
    static func accessFixLink(_ access: SourceAccess) -> BriefDetail.Action? {
        vector("BriefAccess.fixLink", ["self_": access], access.fixLink)
    }
    static func accessContacts(denied: Bool, enabled: Bool, textsWithoutNames: Bool = false) -> SourceAccess? {
        vector("BriefAccess.contacts", ["denied": denied, "enabled": enabled, "textsWithoutNames": textsWithoutNames],
               SourceAccess.contacts(denied: denied, enabled: enabled, textsWithoutNames: textsWithoutNames))
    }
    static func accessSymbol(_ access: SourceAccess) -> String {
        vector("BriefAccess.symbol", ["self_": access], access.symbol)
    }

    // BriefMail
    static func mailImportant(_ needs: [BriefNeed]) -> [BriefNeed] {
        vector("BriefMail.important", ["needs": needs], BriefMail.important(needs))
    }
    static func mailBulkCount(_ needs: [BriefNeed]) -> Int {
        vector("BriefMail.bulkCount", ["needs": needs], BriefMail.bulkCount(needs))
    }
    static func mailPrivateCount(_ needs: [BriefNeed]) -> Int {
        vector("BriefMail.privateCount", ["needs": needs], BriefMail.privateCount(needs))
    }
    static func mailIsPrivate(_ subject: String) -> Bool {
        vector("BriefMail.isPrivate", ["subject": subject], BriefMail.isPrivate(subject))
    }
    static func mailDisplayName(_ sender: String) -> String {
        vector("BriefMail.displayName", ["sender": sender], BriefMail.displayName(sender))
    }
    static func mailWords(_ text: String) -> String {
        vector("BriefMail.words", ["text": text], BriefMail.words(text))
    }
    static func mailSplitPrefix(_ subject: String) -> (tag: String, rest: String) {
        vector("BriefMail.splitPrefix", ["subject": subject], BriefMail.splitPrefix(subject))
    }
    static func mailShown(_ needs: [BriefNeed]) -> [BriefMail.Shown] {
        vector("BriefMail.shown", ["needs": needs], BriefMail.shown(needs))
    }
    static func mailDescribe(_ need: BriefNeed) -> String {
        vector("BriefMail.describe", ["need": need], BriefMail.describe(need))
    }
    static func mailRow(overview: String, needing: [BriefNeed]) -> String {
        vector("BriefMail.row", ["overview": overview, "needing": needing], BriefMail.row(overview: overview, needing: needing))
    }
    static func shownLine(_ shown: BriefMail.Shown) -> String {
        vector("BriefMail.Shown.line", ["self_": shown], shown.line)
    }
    static func shownRowLine(_ shown: BriefMail.Shown) -> String {
        vector("BriefMail.Shown.rowLine", ["self_": shown], shown.rowLine)
    }

    // BriefNeed
    static func needWho(_ need: BriefNeed) -> String { vector("BriefNeed.who", ["self_": need], need.who) }
    static func needIsPlaceholder(_ need: BriefNeed) -> Bool {
        vector("BriefNeed.isPlaceholder", ["self_": need], need.isPlaceholder)
    }

    // BriefTexts
    static func textsName(_ need: BriefNeed) -> String { vector("BriefTexts.name", ["need": need], BriefTexts.name(need)) }
    static func textsWaiting(_ needs: [BriefNeed]) -> [BriefTexts.Person] {
        vector("BriefTexts.waiting", ["needs": needs], BriefTexts.waiting(needs))
    }
    static func textsRowOverview(overview: String, people: [BriefTexts.Person]) -> String {
        vector("BriefTexts.rowOverview", ["overview": overview, "people": people], BriefTexts.row(overview: overview, people: people))
    }
    static func textsUnquoted(_ lines: [String]) -> [String] {
        vector("BriefTexts.unquoted", ["lines": lines], BriefTexts.unquoted(lines))
    }
    static func textsConversation(_ line: String) -> String {
        vector("BriefTexts.conversation", ["line": line], BriefTexts.conversation(line))
    }
    static func textsIsQuiet(_ line: String) -> Bool {
        vector("BriefTexts.isQuiet", ["line": line], BriefTexts.isQuiet(line))
    }
    static func textsAge(_ since: Double, now: Double) -> String {
        vector("BriefTexts.age", ["since": since, "now": now], BriefTexts.age(since, now: now))
    }
    static func textsRow(_ people: [BriefTexts.Person]) -> String {
        vector("BriefTexts.row", ["people": people], BriefTexts.row(people))
    }

    // BriefTile
    static func tileMoved(_ tile: BriefTile, _ offset: Int) -> BriefTile {
        vector("BriefTile.moved", ["self_": tile, "offset": offset], tile.moved(offset))
    }
    static func tileTitle(_ tile: BriefTile) -> String { vector("BriefTile.title", ["self_": tile], tile.title) }
    static func tileShortcut(_ tile: BriefTile) -> Character { vector("BriefTile.shortcut", ["self_": tile], tile.shortcut) }

    // BriefTiles
    static func tilesTodo(dated: [BriefTodo], tasks: [BriefTodo], now: Double, dayStart: Double, dayEnd: Double,
                          isToday: Bool) -> [BriefTodo] {
        vector("BriefTiles.todo", ["dated": dated, "tasks": tasks, "now": now, "dayStart": dayStart, "dayEnd": dayEnd,
                                   "isToday": isToday],
               BriefTiles.todo(dated: dated, tasks: tasks, now: now, dayStart: dayStart, dayEnd: dayEnd, isToday: isToday))
    }
    static func tilesKey(_ title: String) -> String { vector("BriefTiles.key", ["title": title], BriefTiles.key(title)) }
    static func tilesIsOverdue(_ todo: BriefTodo, now: Double, dayStart: Double) -> Bool {
        vector("BriefTiles.isOverdue", ["todo": todo, "now": now, "dayStart": dayStart],
               BriefTiles.isOverdue(todo, now: now, dayStart: dayStart))
    }
    static func tilesTodayDetail(_ todos: [BriefTodo], now: Double, dayStart: Double, clock: BriefTimeFn,
                                 reminders: SourceAccess? = nil) -> BriefDetail {
        vector("BriefTiles.todayDetail", ["todos": todos, "now": now, "dayStart": dayStart,
                                          "clock": VectorFunction(name: clock.name), "reminders": reminders],
               BriefTiles.todayDetail(todos, now: now, dayStart: dayStart, clock: clock.call, reminders: reminders))
    }
    static func tilesEventsDetail(today: [BriefDetail.Line], unsynced: Bool, soon: [UpcomingItem]?, when: BriefItemFn,
                                  access: SourceAccess? = nil) -> BriefDetail {
        vector("BriefTiles.eventsDetail", ["today": today, "unsynced": unsynced, "soon": soon,
                                           "when": VectorFunction(name: when.name), "access": access],
               BriefTiles.eventsDetail(today: today, unsynced: unsynced, soon: soon, when: when.call, access: access))
    }
    static func tilesGlance(_ lines: [DayTimeline.BriefLine], mailProse: String?) -> [BriefDetail.Line] {
        vector("BriefTiles.glance", ["lines": lines, "mailProse": mailProse], BriefTiles.glance(lines, mailProse: mailProse))
    }
    static func tilesEmptyTop(unread: [String], uncheckedMail: UncheckedMail = UncheckedMail()) -> String {
        vector("BriefTiles.emptyTop", ["unread": unread, "uncheckedMail": uncheckedMail],
               BriefTiles.emptyTop(unread: unread, uncheckedMail: uncheckedMail))
    }
    static func tilesTop(picked: [NeedsYouRow], todos: [BriefDetail.Line], next: BriefDetail.Line?, limit: Int = 3) -> [BriefDetail.Line] {
        vector("BriefTiles.top", ["picked": picked, "todos": todos, "next": next, "limit": limit],
               BriefTiles.top(picked: picked, todos: todos, next: next, limit: limit))
    }

    // BriefPlate
    static func plateUrgency(_ entry: BriefPlate.Entry, now: Double, dayStart: Double, todayEnd: Double,
                             tomorrowEnd: Double) -> BriefPlate.Urgency {
        vector("BriefPlate.urgency", ["entry": entry, "now": now, "dayStart": dayStart, "todayEnd": todayEnd,
                                      "tomorrowEnd": tomorrowEnd],
               BriefPlate.urgency(entry, now: now, dayStart: dayStart, todayEnd: todayEnd, tomorrowEnd: tomorrowEnd))
    }
    static func plateOrder(_ entries: [BriefPlate.Entry], now: Double, dayStart: Double, todayEnd: Double,
                           tomorrowEnd: Double) -> [BriefPlate.Entry] {
        vector("BriefPlate.order", ["entries": entries, "now": now, "dayStart": dayStart, "todayEnd": todayEnd,
                                    "tomorrowEnd": tomorrowEnd],
               BriefPlate.order(entries, now: now, dayStart: dayStart, todayEnd: todayEnd, tomorrowEnd: tomorrowEnd))
    }
    static func plateMoreParts(hiddenTodos: Int, hiddenSchool: Int) -> [String] {
        vector("BriefPlate.moreParts", ["hiddenTodos": hiddenTodos, "hiddenSchool": hiddenSchool],
               BriefPlate.moreParts(hiddenTodos: hiddenTodos, hiddenSchool: hiddenSchool))
    }
    static func plateSideBySide(width: CGFloat, textScale: CGFloat) -> Bool {
        vector("BriefPlate.sideBySide", ["width": Double(width), "textScale": Double(textScale)],
               BriefPlate.sideBySide(width: width, textScale: textScale))
    }
    static func plateShown(sideBySide: Bool) -> Int {
        vector("BriefPlate.shown", ["sideBySide": sideBySide], BriefPlate.shown(sideBySide: sideBySide))
    }
    static func plateHeading(_ title: String, count: Int) -> String {
        vector("BriefPlate.heading", ["title": title, "count": count], BriefPlate.heading(title, count: count))
    }
    static func plateWho(_ raw: String) -> String { vector("BriefPlate.who", ["raw": raw], BriefPlate.who(raw)) }
    static func plateQuoteRepeats(_ quote: String, title: String) -> Bool {
        vector("BriefPlate.quoteRepeats", ["quote": quote, "title": title], BriefPlate.quoteRepeats(quote, title: title))
    }
    static func plateWords(_ text: String) -> [String] { vector("BriefPlate.words", ["text": text], BriefPlate.words(text)) }
    static func plateCalendarLine(upcoming: [String], allDay: [String], earlierToday: Int, calendarUnread: Bool,
                                  calendarBuilding: Bool = false) -> String {
        vector("BriefPlate.calendarLine", ["upcoming": upcoming, "allDay": allDay, "earlierToday": earlierToday,
                                           "calendarUnread": calendarUnread, "calendarBuilding": calendarBuilding],
               BriefPlate.calendarLine(upcoming: upcoming, allDay: allDay, earlierToday: earlierToday,
                                       calendarUnread: calendarUnread, calendarBuilding: calendarBuilding))
    }
    static func plateSplitCourse(_ title: String) -> (title: String, course: String) {
        vector("BriefPlate.splitCourse", ["title": title], BriefPlate.splitCourse(title))
    }
    static func plateIsCourseCode(_ text: String) -> Bool {
        vector("BriefPlate.isCourseCode", ["text": text], BriefPlate.isCourseCode(text))
    }

    // BriefReady
    static func readyCardTag(method: String, hasDraft: Bool) -> String {
        vector("BriefReady.cardTag", ["method": method, "hasDraft": hasDraft], BriefReady.cardTag(method: method, hasDraft: hasDraft))
    }
    static func readyStudyTag(id: String, opensMaterial: Bool) -> String {
        vector("BriefReady.studyTag", ["id": id, "opensMaterial": opensMaterial],
               BriefReady.studyTag(id: id, opensMaterial: opensMaterial))
    }
    static func readyDueTag(day: String) -> String? { vector("BriefReady.dueTag", ["day": day], BriefReady.dueTag(day: day)) }
    static func readyDueMaterial(id: String?, kind: String, scope: String, canMake: Bool) -> BriefReady.DueMaterial {
        vector("BriefReady.dueMaterial", ["id": id, "kind": kind, "scope": scope, "canMake": canMake],
               BriefReady.dueMaterial(id: id, kind: kind, scope: scope, canMake: canMake))
    }
    static func readyDueLink(urlKind: String?) -> (label: String, help: String)? {
        vector("BriefReady.dueLink", ["urlKind": urlKind], BriefReady.dueLink(urlKind: urlKind))
    }
    static func readyRowsShown(sideBySide: Bool) -> Int {
        vector("BriefReady.rowsShown", ["sideBySide": sideBySide], BriefReady.rowsShown(sideBySide: sideBySide))
    }
    static func readySource(read: Int, at: String) -> String? {
        vector("BriefReady.source", ["read": read, "at": at], BriefReady.source(read: read, at: at))
    }
    static func readySourceShort(read: Int, at: String) -> String? {
        vector("BriefReady.sourceShort", ["read": read, "at": at], BriefReady.sourceShort(read: read, at: at))
    }
    static func readySourceForms(read: Int, at: String, sideBySide: Bool) -> [String] {
        vector("BriefReady.sourceForms", ["read": read, "at": at, "sideBySide": sideBySide],
               BriefReady.sourceForms(read: read, at: at, sideBySide: sideBySide))
    }
    static func readyTagColumn(_ tags: [String], charWidth: CGFloat) -> CGFloat {
        let column = BriefReady.tagColumn(tags, charWidth: charWidth)
        vector("BriefReady.tagColumn", ["tags": tags, "charWidth": Double(charWidth)], Double(column))
        return column
    }
    static func readyEmptyLine(read: Int, at: String, actingToday: Int?) -> String {
        vector("BriefReady.emptyLine", ["read": read, "at": at, "actingToday": actingToday],
               BriefReady.emptyLine(read: read, at: at, actingToday: actingToday))
    }
    static func readyContextLine(_ context: String) -> String? {
        vector("BriefReady.contextLine", ["context": context], BriefReady.contextLine(context))
    }
    static func readyContextSpoken(_ line: String) -> String {
        vector("BriefReady.contextSpoken", ["line": line], BriefReady.contextSpoken(line))
    }
    static func readyRowDetail(context: String, sendsDraft: Bool, otherwise: String) -> String {
        vector("BriefReady.rowDetail", ["context": context, "sendsDraft": sendsDraft, "otherwise": otherwise],
               BriefReady.rowDetail(context: context, sendsDraft: sendsDraft, otherwise: otherwise))
    }
    static func readyDraftQuote(_ draft: String) -> String? {
        vector("BriefReady.draftQuote", ["draft": draft], BriefReady.draftQuote(draft))
    }
    static func readyIsMailDraftMark(_ line: String) -> Bool {
        vector("BriefReady.isMailDraftMark", ["line": line], BriefReady.isMailDraftMark(line))
    }

    // BriefLists
    static func listsSchoolHeading(dueToday: Int, total: Int) -> String {
        vector("BriefLists.schoolHeading", ["dueToday": dueToday, "total": total],
               BriefLists.schoolHeading(dueToday: dueToday, total: total))
    }
    static func listsAttentionHeading(replies: Int, total: Int) -> String {
        vector("BriefLists.attentionHeading", ["replies": replies, "total": total],
               BriefLists.attentionHeading(replies: replies, total: total))
    }
    static func listsDueToday(_ dues: [Double?], dayStart: Double, dayEnd: Double) -> Int {
        vector("BriefLists.dueToday", ["dues": dues, "dayStart": dayStart, "dayEnd": dayEnd],
               BriefLists.dueToday(dues, dayStart: dayStart, dayEnd: dayEnd))
    }
    static func listsDueWord(_ label: String) -> String { vector("BriefLists.dueWord", ["label": label], BriefLists.dueWord(label)) }
    static func listsTodosShown(sideBySide: Bool) -> Int {
        vector("BriefLists.todosShown", ["sideBySide": sideBySide], BriefLists.todosShown(sideBySide: sideBySide))
    }
    static func listsSchoolShown(sideBySide: Bool) -> Int {
        vector("BriefLists.schoolShown", ["sideBySide": sideBySide], BriefLists.schoolShown(sideBySide: sideBySide))
    }
    static func listsCutLine(_ count: Int) -> String { vector("BriefLists.cutLine", ["count": count], BriefLists.cutLine(count)) }
    static func listsSkippedLabel(_ count: Int, open: Bool) -> String {
        vector("BriefLists.skippedLabel", ["count": count, "open": open], BriefLists.skippedLabel(count, open: open))
    }
    static func listsNotListed(_ count: Int) -> String {
        vector("BriefLists.notListed", ["count": count], BriefLists.notListed(count))
    }
}

/// Calls the BriefSummary logic the checks above don't reach, with invented data, so the Linux port is
/// held to it too.
func briefExtraVectors(_ check: (Bool, String) -> Void) {
    check(BriefV.composedHeader("## Today") == "Today" && BriefV.composedHeader("**") == nil && BriefV.composedHeader("****") == nil
          && BriefV.composedHeader("**a**b**") == nil && BriefV.composedHeader("plain") == nil && BriefV.composedHeader("#") == nil,
          "header edges")
    check(BriefV.composedKind("\u{1F4C5} Today") == .calendar && BriefV.composedKind("\u{1F464} Today Club") == nil
          && BriefV.composedKind("Email digest") == .mail && BriefV.composedKind("Mail") == .mail && BriefV.composedKind("Elsewhere") == nil,
          "section kinds")
    check(BriefV.composedIsClosing("Let me know if you\u{2019}d like me to dig into it") && !BriefV.composedIsClosing("Let me know"),
          "closing line")
    check(BriefV.composedPlainLine("\u{2022} **Bold** thing") == "Bold thing" && BriefV.composedPlainLine("\u{2013} dash") == "dash"
          && BriefV.composedPlainLine("* star") == "star" && BriefV.composedPlainLine("no bullet") == "no bullet", "plain lines")
    _ = BriefV.composedParse("Hello\r\n**\u{1F9ED} Keeping in mind**\r\n- one\u{2028}- two\n\n   \n# Messages\n## Sub")
    _ = BriefV.upcomingParse(["id": "x", "title": "T", "when_ts": Double.infinity])
    _ = BriefV.upcomingParse(["id": "x", "title": "T", "when_ts": 5, "all_day": false, "calendar_read_only": true, "kind": "assignment"])
    check(BriefV.upcomingIsReminder(UpcomingItem(id: "a", title: "A", when: 1, allDay: false, source: "calendar", kind: "assignment"))
          && !BriefV.upcomingIsReminder(UpcomingItem(id: "a", title: "A", when: 1, allDay: false, source: "calendar", kind: "event")),
          "reminder kinds")
    let rows = [BriefDetail.Line(id: "a", leading: "", text: "A"), BriefDetail.Line(id: "b", leading: "", text: "B"),
                BriefDetail.Line(id: "c", leading: "", text: "C")]
    let folded = BriefV.detailFolding(rows, after: 1)
    check(folded.map(\.folded) == [false, true, true] && BriefV.detailMoreLabel(2) == "+2 more \u{00B7} Show all", "folding")
    let foldedDetail = BriefDetail(lines: folded, source: .mail)
    check(BriefV.detailVisible(foldedDetail, showAll: true).map(\.id) == ["a", "b", "c", "more"]
          && BriefV.detailVisible(BriefDetail(lines: rows, source: .mail), showAll: false).count == 3, "visible with and without folds")
    _ = BriefV.detailUnread(SourceAccess(source: "calendar", ready: false, state: "syncing"), source: .calendar)
    _ = BriefV.detailUnread(SourceAccess(source: "email", ready: false, blocked: "mail_not_configured"), source: .mail)
    let unchecked = SourceAccess.mail(SourceAccess(source: "email", ready: true), readBy: [], unchecked: UncheckedMail(reconnect: ["a@x.com"]))
    _ = BriefV.accessFixLink(unchecked)
    _ = BriefV.accessFixLink(SourceAccess(source: "email", ready: false, blocked: "mail_automation"))
    _ = BriefV.accessFixLink(SourceAccess(source: "email", ready: false, blocked: "mail_not_configured"))
    _ = BriefV.accessFixLink(SourceAccess(source: "notes", ready: false, blocked: "notes_closed"))
    _ = BriefV.accessFixLink(SourceAccess(source: "email", ready: true))
    _ = BriefV.accessFixLink(SourceAccess(source: "messages", ready: false, state: "syncing"))
    _ = BriefV.accessFixLink(SourceAccess(source: "email", ready: false))
    _ = BriefV.accessSymbol(SourceAccess(source: "calendar", ready: true))
    _ = BriefV.accessContacts(denied: true, enabled: true, textsWithoutNames: true)
    _ = BriefV.accessContacts(denied: false, enabled: true)
    _ = BriefV.accessContacts(denied: false, enabled: false, textsWithoutNames: true)
    // Mail: ordering, collapsing, prefixes, names.
    let needs = [BriefNeed(title: "Updated invitation: Standup", sender: "Cal Host", person: true, received: 10),
                 BriefNeed(title: "Invitation: Standup", sender: "Cal Host", person: true, received: 20),
                 BriefNeed(title: "Fwd: Notes", sender: "Ann <ann@example.org>", person: false, received: 30),
                 BriefNeed(title: "Re: Notes", sender: "\"Ann\" <ann@example.org>", person: false, received: nil),
                 BriefNeed(title: "   ", sender: "Blank", person: true, received: 5),
                 BriefNeed(title: "Weekly digest: CMP 140", sender: "List"),
                 BriefNeed(title: "Authentication details omitted", sender: "Bank")]
    check(BriefV.mailImportant(needs).count == 5 && BriefV.mailBulkCount(needs) == 1 && BriefV.mailPrivateCount(needs) == 1,
          "important, bulk and private counts")
    let collapsedNeeds = BriefV.mailShown(needs)
    check(collapsedNeeds.count == 3 && BriefV.shownLine(collapsedNeeds[0]).contains("Standup"), "shown")
    _ = collapsedNeeds.map { BriefV.shownRowLine($0) }
    check(BriefV.mailWords("Tech Week: starts today!") == " tech week starts today " && BriefV.mailWords("\u{1F389}").isEmpty,
          "words")
    check(BriefV.mailDisplayName("  \"Quill\" <j@x.edu> ") == "Quill" && BriefV.mailDisplayName("plain name") == "plain name"
          && BriefV.mailDisplayName("<>") == "<>", "display names, more")
    check(BriefV.mailSplitPrefix("Accepted: Lunch") == ("Accepted", "Lunch") && BriefV.mailSplitPrefix("Tentatively accepted: Lunch").tag == "Tentative"
          && BriefV.mailSplitPrefix("Fw: Re: Hi").tag == "Fwd" && BriefV.mailSplitPrefix("  ").rest == "  ", "prefixes, more")
    check(BriefV.mailRow(overview: " ", needing: []) == "Nothing needs you" && BriefV.mailRow(overview: "", needing: [BriefNeed(title: "x", sender: "A")]) == "1 needs you",
          "mail row without a gist")
    check(BriefV.needWho(BriefNeed(title: "x", sender: " Ann ")) == "Ann"
          && BriefV.needIsPlaceholder(BriefNeed(title: "\u{2026}")) && !BriefV.needIsPlaceholder(BriefNeed(title: "\u{2026}", sender: "Ann")),
          "need helpers")
    check(BriefV.mailDescribe(BriefNeed(title: "", sender: "Ann")) == "Ann \u{00B7} (no subject)", "blank subject")
    // Texts.
    check(BriefV.textsName(BriefNeed(title: "Priya in Family: hello", sender: "Priya in Family")) == "Priya in Family"
          && BriefV.textsName(BriefNeed(title: "Jo: hi")) == "Jo" && BriefV.textsName(BriefNeed(title: "no colon here")) == "Someone"
          && BriefV.textsName(BriefNeed(title: String(repeating: "x", count: 41) + ": hi")) == "Someone", "text names")
    check(BriefV.textsRowOverview(overview: "", people: []) == "Nobody waiting"
          && BriefV.textsRowOverview(overview: " ", people: [BriefTexts.Person(name: "A", count: 1, latest: nil)]) == "1 waiting on you",
          "texts row without a gist")
    check(BriefV.textsUnquoted(["a \u{2014} b", "q \"x\"", "   ", "plain"]) == ["a", "plain"]
          && BriefV.textsConversation("Sam \u{00B7} 2 messages") == "Sam" && BriefV.textsConversation("no dot").isEmpty
          && BriefV.textsIsQuiet("No important recent messages.") && !BriefV.textsIsQuiet("Sam"), "texts helpers")
    check(BriefV.textsAge(100, now: 100 + 7200) == "2h" && BriefV.textsAge(100, now: 50) == "1m", "age, more")
    // Tiles.
    check(BriefV.tileMoved(.events, 6) == .mail && BriefV.tileMoved(.today, -5) == .events, "tiles wrap, more")
    check(BriefTile.allCases.map { BriefV.tileTitle($0) } == ["Today", "Mail", "Messages", "Events"]
          && BriefTile.allCases.map { BriefV.tileShortcut($0) } == ["1", "2", "3", "4"], "tile words")
    check(BriefV.tilesKey("  Review:   Essay\tOutline ") == "essay outline" && BriefV.tilesKey("review: x") == "review: x", "todo keys")
    let todoNow = 1_000_000.0
    check(BriefV.tilesIsOverdue(BriefTodo(id: "a", title: "A", due: todoNow - 1), now: todoNow, dayStart: todoNow - 100)
          && !BriefV.tilesIsOverdue(BriefTodo(id: "a", title: "A", due: todoNow - 1, allDay: true), now: todoNow, dayStart: todoNow - 100)
          && !BriefV.tilesIsOverdue(BriefTodo(id: "a", title: "A"), now: todoNow, dayStart: todoNow - 100), "overdue")
    _ = BriefV.tilesTodo(dated: [BriefTodo(id: "d1", title: "Due", due: todoNow + 60), BriefTodo(id: "d2", title: "Later", due: todoNow + 9_000_000)],
                         tasks: [BriefTodo(id: "t1", title: "due")], now: todoNow, dayStart: todoNow - 100, dayEnd: todoNow + 80_000, isToday: false)
    _ = BriefV.tilesTodayDetail([BriefTodo(id: "x", title: "Soon", due: todoNow + 5)], now: todoNow, dayStart: todoNow - 100,
                                clock: BriefFns.clockNine, reminders: SourceAccess(source: "reminders", ready: false, state: "syncing"))
    _ = BriefV.tilesTodayDetail([], now: todoNow, dayStart: todoNow - 100, clock: BriefFns.clockNine,
                                reminders: SourceAccess(source: "reminders", ready: true))
    _ = BriefV.tilesEventsDetail(today: [], unsynced: false, soon: [], when: BriefFns.whenBlank,
                                 access: SourceAccess(source: "calendar", ready: false, blocked: "calendar_access"))
    _ = BriefV.tilesEmptyTop(unread: ["email"], uncheckedMail: UncheckedMail(reconnect: ["a@x.com"], syncing: ["b@x.com"]))
    _ = BriefV.tilesTop(picked: [], todos: [BriefDetail.Line(id: "m", leading: "", text: "Muted", muted: true),
                                            BriefDetail.Line(id: "a", leading: "", text: "A"), BriefDetail.Line(id: "b", leading: "", text: "a")],
                        next: nil, limit: 2)
    _ = BriefV.detailMail(needing: [BriefNeed(title: "Hello", sender: "Ann", person: true)], ready: true, summary: ["Ann wrote hello"],
                          prose: "  ")
    _ = BriefV.detailMail(needing: [], ready: false, summary: [], access: SourceAccess(source: "email", ready: false, state: "syncing"))
    _ = BriefV.detailMail(needing: [], ready: true, summary: ["a", "b", "c", "d", "e", "f", "g", "h", "i", "j"])
    _ = BriefV.detailTexts(needing: [BriefNeed(title: "x", sender: "Pat", received: 5)], ready: true,
                           summary: ["No important recent messages", "Pat \u{00B7} 1 message", "Sam \u{00B7} 2 messages"], age: BriefFns.ageOneHour)
    _ = BriefV.detailTexts(needing: [], ready: true, summary: [], age: BriefFns.ageBlank)
    // Plate.
    check(BriefV.plateWords("Don't  STOP: it's 4pm") == ["don", "t", "stop", "it", "s", "4pm"], "plate words")
    check(BriefV.plateUrgency(.init(key: "n", title: "N", due: .nan), now: 10, dayStart: 0, todayEnd: 20, tomorrowEnd: 30) == .undated,
          "a due time that isn't a number is undated")
    _ = BriefV.plateOrder([.init(key: "a", title: "File 10", due: nil), .init(key: "b", title: "file 2", due: nil),
                           .init(key: "c", title: "Zed", due: 5, overdue: true), .init(key: "d", title: "zed", due: nil)],
                          now: 10, dayStart: 0, todayEnd: 20, tomorrowEnd: 30)
    check(BriefV.plateWho("Sam in Group \"Study\"") == "Sam in Study" && BriefV.plateWho("  Sam  ") == "Sam"
          && BriefV.plateWho("A in B in C") == "A in B in C" && BriefV.plateWho("of 3") == "A group of 3" && BriefV.plateWho("of x") == "of x",
          "who, more")
    check(BriefV.plateQuoteRepeats("a b c d e", title: "a b") == false && BriefV.plateQuoteRepeats("x", title: "") == false, "quote repeats, more")
    check(BriefV.plateCalendarLine(upcoming: [], allDay: [], earlierToday: 0, calendarUnread: false, calendarBuilding: true)
          == "Calendar is still coming in", "calendar still coming in")
    check(BriefV.plateIsCourseCode("QNT-210A") && BriefV.plateIsCourseCode("cs 101") == false && BriefV.plateIsCourseCode("A 1") == false
          && BriefV.plateIsCourseCode("CS 101 x y") == false && BriefV.plateIsCourseCode("") == false
          && BriefV.plateIsCourseCode("ABCDEF 1") == false && BriefV.plateIsCourseCode("CS101A") && BriefV.plateIsCourseCode("12:30") == false,
          "course codes")
    check(BriefV.plateSplitCourse("Readings (CS 101") == ("Readings (CS 101", "") && BriefV.plateSplitCourse("") == ("", "")
          && BriefV.plateSplitCourse("Plan [Dr. X]") == ("Plan [Dr. X]", ""), "course splits, more")
    // Ready and lists.
    check(BriefV.readyContextLine("  a \n b  ") == "a b" && BriefV.readyDraftQuote("a\r\nb") == "\u{201C}a b\u{201D}", "ready lines")
    check(BriefV.readyDueMaterial(id: "g", kind: "guide", scope: "elsewhere", canMake: false) == .none
          && BriefV.readyDueMaterial(id: "q", kind: "quiz", scope: "course", canMake: true) == .makeGuide, "due material, more")
    check(BriefV.readyTagColumn(["\u{1F469}\u{200D}\u{1F4BB} DEV"], charWidth: 6.5) == 45, "a joined emoji counts as one character")
    check(BriefV.listsCutLine(3) == "3 more not shown" && BriefV.listsSkippedLabel(1, open: false) == "Skipped 1 newsletter \u{00B7} Show"
          && BriefV.listsSkippedLabel(12, open: true) == "Hide skipped" && BriefV.listsNotListed(4) == "+4 older not listed", "list lines")
    check(BriefV.listsSchoolShown(sideBySide: false) == 2 && BriefV.listsDueToday([nil], dayStart: 0, dayEnd: 1) == 0, "list sizes")
    check(BriefV.scheduleParse(["times": ["morning": 8.9, "evening": 20], "first_brief_building": 1])?.morning == 8
          && BriefV.scheduleParse(["times": ["morning": "8", "evening": 20]]) == nil
          && BriefV.scheduleParse(["times": ["morning": 8, "evening": 11]]) == nil
          && BriefV.scheduleParse(["times": 5]) == nil, "schedule parse edges")
    check(BriefV.scheduleNoSummaryLine(BriefSchedule(morning: 7, evening: 18), hour: 7, locale: Locale(identifier: "en_GB"))
          == "Summaries arrive at 07:00 and 18:00 \u{00B7} or press Refresh", "no summary line, 24 hour")
}

import Foundation

/// MailRecache: when Google isn't covering mail, the read order, the 30-minute rate limit, the
/// person-quit rule and quitting only a Mail Harbor opened. Pure; compiled with MailRecache.swift alone.
@main
struct MailRecacheChecks {
    static func main() {
        var count = 0
        var failed = 0
        func check(_ condition: Bool, _ message: String) {
            count += 1
            if !condition { failed += 1; print("FAIL: \(message)") }
        }
        typealias M = MailRecache
        let now = Date(timeIntervalSince1970: 1_790_000_000)
        func ago(_ minutes: Double) -> Date { now.addingTimeInterval(-minutes * 60) }
        let base = M.Facts(mailOpen: false, indexRead: false, automationAllowed: true, gmailCovers: false,
                           lastRead: nil, lastOpenedByHarbor: nil, userQuitAt: nil)

        // Trigger: Google covers mail only when connected AND synced in the last 30 minutes.
        check(!M.gmailCovers([], now: now), "no Google account: not covered")
        check(M.gmailCovers([.init(connected: true, lastSync: ago(5))], now: now), "connected and fresh: covered")
        check(!M.gmailCovers([.init(connected: true, lastSync: ago(45))], now: now), "offline (stale sync): not covered")
        check(!M.gmailCovers([.init(connected: false, lastSync: ago(1))], now: now), "expired sign-in: not covered")
        check(!M.gmailCovers([.init(connected: true, lastSync: nil)], now: now), "never synced: not covered")
        check(M.gmailCovers([.init(connected: false, lastSync: nil), .init(connected: true, lastSync: ago(1))], now: now),
              "one healthy account is enough")

        // Order: open Mail → script it; closed with the index → index; only then open Mail.
        var f = base; f.mailOpen = true
        check(M.route(f, now: now) == .mailApp, "(a) Mail open and allowed: script it")
        // The index only moves while Mail runs: without Google, a good index read still opens Mail
        // hidden once no live read is fresh, at most every 30 minutes.
        f = base; f.indexRead = true
        check(M.route(f, now: now) == .openMail, "(b) index read, no Google, no live read: open Mail hidden")
        f = base; f.indexRead = true; f.lastRead = ago(1)
        check(M.route(f, now: now) == .openMail, "an index read alone never makes the cache fresh")
        f = base; f.indexRead = true; f.lastLiveRead = ago(10)
        check(M.route(f, now: now) == .none(.cacheFresh), "index read, live read 10 min ago: leave Mail closed")
        f = base; f.indexRead = true; f.lastLiveRead = ago(31)
        check(M.route(f, now: now) == .openMail, "index read, live read 31 min ago: open Mail hidden")
        f = base; f.indexRead = true; f.lastOpenedByHarbor = ago(29)
        check(M.route(f, now: now) == .none(.openedRecently), "index read, opened 29 min ago: wait")
        f = base; f.indexRead = true; f.userQuitAt = ago(14)
        check(M.route(f, now: now) == .none(.userQuitRecently), "index read, person quit 14 min ago: leave it")
        f = base; f.indexRead = true; f.automationAllowed = false
        check(M.route(f, now: now) == .openMail, "index read, no Automation: open Mail hidden, read the index")
        f = base; f.indexRead = true; f.automationAllowed = false; f.lastLiveRead = ago(10)
        check(M.route(f, now: now) == .none(.cacheFresh), "no Automation, live index read 10 min ago: fresh")
        f = base; f.indexRead = true; f.gmailCovers = true
        check(M.route(f, now: now) == .envelopeIndex, "the index is read even when Google covers mail")
        check(M.route(base, now: now) == .openMail, "(c) neither, Google off, allowed: open Mail")
        f = base; f.gmailCovers = true
        check(M.route(f, now: now) == .none(.gmailCovers), "Google covering every Mail account: never open Mail")
        f = base; f.automationAllowed = false
        check(M.route(f, now: now) == .none(.automationNotAllowed), "Automation not allowed: today's behaviour")
        f = base; f.mailOpen = true; f.automationAllowed = false
        check(M.route(f, now: now) == .none(.automationNotAllowed), "Mail open but not allowed: never asks")
        f = base; f.mailInstalled = false
        check(M.route(f, now: now) == .none(.mailMissing), "no Mail app: nothing to open")

        // An unchecked Google account: an index read can't vouch for it, only a live Mail.app read can.
        let expired = M.GmailAccount(connected: false, lastSync: ago(1))
        let healthy = M.GmailAccount(connected: true, lastSync: ago(1))
        check(!M.gmailLeavesUnchecked([], now: now), "no Google account: nothing unchecked")
        check(!M.gmailLeavesUnchecked([healthy], now: now), "all healthy: nothing unchecked")
        check(M.gmailLeavesUnchecked([expired], now: now), "expired sign-in: unchecked")
        check(M.gmailLeavesUnchecked([healthy, expired], now: now), "healthy plus expired: still unchecked")
        check(M.gmailLeavesUnchecked([.init(connected: true, lastSync: ago(45))], now: now), "offline: unchecked")
        check(M.gmailLeavesUnchecked([.init(connected: true, lastSync: nil)], now: now), "never synced: unchecked")
        check(M.gmailCovers([healthy, expired], now: now), "healthy plus expired still 'covers' on its own")
        var u = base; u.indexRead = true; u.gmailUnchecked = true; u.gmailCovers = true
        check(M.route(u, now: now) == .openMail, "index read + healthy + expired, no live read: open Mail")
        u = base; u.indexRead = true; u.gmailUnchecked = true; u.lastRead = ago(1)
        check(M.route(u, now: now) == .openMail, "index read fresh but no live read: open Mail")
        u.lastLiveRead = ago(10)
        check(M.route(u, now: now) == .none(.cacheFresh), "live read 10 min ago: fresh")
        u.lastLiveRead = ago(31)
        check(M.route(u, now: now) == .openMail, "live read 31 min ago: stale")
        u = base; u.indexRead = true; u.gmailUnchecked = true; u.automationAllowed = false
        check(M.route(u, now: now) == .openMail, "unchecked, no Automation but the index: open Mail")
        u = base; u.gmailUnchecked = true; u.automationAllowed = false
        check(M.route(u, now: now) == .none(.automationNotAllowed), "unchecked, no Automation, no index: none")
        u = base; u.indexRead = true; u.gmailUnchecked = true; u.mailInstalled = false
        check(M.route(u, now: now) == .none(.mailMissing), "unchecked but no Mail app: none")
        u = base; u.indexRead = true; u.gmailUnchecked = true; u.lastOpenedByHarbor = ago(29)
        check(M.route(u, now: now) == .none(.openedRecently), "unchecked, opened 29 min ago: wait")
        u = base; u.indexRead = true; u.gmailUnchecked = true; u.userQuitAt = ago(14)
        check(M.route(u, now: now) == .none(.userQuitRecently), "unchecked, person quit 14 min ago: leave it")
        u = base; u.mailOpen = true; u.indexRead = true; u.gmailUnchecked = true
        check(M.route(u, now: now) == .mailApp, "unchecked with Mail open: script it")
        u = base; u.gmailUnchecked = true; u.gmailCovers = true
        check(M.route(u, now: now) == .openMail, "no index, healthy plus expired: open Mail")
        u = base; u.indexRead = true; u.gmailCovers = true
        check(M.route(u, now: now) == .envelopeIndex, "all healthy: the index, unchanged")
        u = base; u.gmailCovers = true
        check(M.route(u, now: now) == .none(.gmailCovers), "all healthy, no index: covers, unchanged")

        // Mixed accounts: a healthy Gmail covers only the Mail accounts bound to it.
        let gmail = M.GmailAccount(connected: true, lastSync: ago(1), email: "Person@Gmail.example")
        let googleInMail = M.MailAccount(id: "G-1", name: "Google", address: "person@gmail.example")
        let iCloud = M.MailAccount(id: "I-1", name: "iCloud", address: "person@icloud.example")
        let exchange = M.MailAccount(id: "E-1", name: "Work", address: "")
        check(M.mailHoldsUncovered([googleInMail, iCloud], google: [gmail]), "Gmail + iCloud: iCloud is uncovered")
        check(M.mailHoldsUncovered([googleInMail, exchange], google: [gmail]), "Gmail + Exchange: Exchange is uncovered")
        check(!M.mailHoldsUncovered([googleInMail], google: [gmail]), "Gmail only, bound by its signed-in address: covered")
        check(!M.mailHoldsUncovered([.init(id: "G-1", name: "person@gmail.example")], google: [gmail]),
              "Gmail only, Mail names it by the address: covered")
        var picked = gmail; picked.mailAccountID = "G-1"
        check(!M.mailHoldsUncovered([.init(id: "G-1", name: "Google")], google: [picked]),
              "Gmail only, the Mail account the person picked: covered")
        check(M.mailHoldsUncovered([.init(id: "G-1", name: "Google")], google: [gmail]),
              "Gmail only but unmatched (no address): read, not assumed covered")
        check(M.mailHoldsUncovered([iCloud], google: []), "no Gmail: every Mail account is uncovered")
        check(!M.mailHoldsUncovered([], google: [gmail]), "no Mail accounts known: nothing uncovered")
        check(!M.mailHoldsUncovered([.init(id: "*", name: "Mail")], google: [gmail]), "the unified fallback isn't an account")
        check(M.gmailCovers([gmail], now: now) && !M.gmailLeavesUnchecked([gmail], now: now), "the Gmail itself is healthy")
        // Gmail + iCloud/Exchange, Mail closed: Mail is opened for the other accounts, at the
        // non-Gmail cadence (stale cache, 30-minute limit, person-quit grace, offline).
        var mixed = base; mixed.gmailCovers = true; mixed.mailUncovered = true
        check(M.route(mixed, now: now) == .openMail, "Gmail + another account, no index: open Mail")
        mixed.indexRead = true
        check(M.route(mixed, now: now) == .openMail, "Gmail + another account, index read, no live read: open Mail")
        mixed.lastRead = ago(1)
        check(M.route(mixed, now: now) == .openMail, "an index read can't vouch for the other account")
        mixed.lastLiveRead = ago(10)
        check(M.route(mixed, now: now) == .none(.cacheFresh), "live read 10 min ago: leave Mail closed")
        mixed.lastLiveRead = ago(31)
        check(M.route(mixed, now: now) == .openMail, "live read 31 min ago: open Mail")
        mixed.lastOpenedByHarbor = ago(29)
        check(M.route(mixed, now: now) == .none(.openedRecently), "opened 29 min ago: wait")
        mixed.lastOpenedByHarbor = nil; mixed.offHours = true; mixed.lastLiveRead = ago(45)
        check(M.route(mixed, now: now) == .none(.cacheFresh), "off-hours: once an hour, as without Gmail")
        mixed = base; mixed.gmailCovers = true; mixed.mailUncovered = true; mixed.userQuitAt = ago(14)
        check(M.route(mixed, now: now) == .none(.userQuitRecently), "person quit 14 min ago: leave it")
        mixed = base; mixed.gmailCovers = true; mixed.mailUncovered = true; mixed.online = false
        check(M.route(mixed, now: now) == .none(.offline), "offline: leave Mail closed")
        mixed = base; mixed.gmailCovers = true; mixed.mailUncovered = true; mixed.mailOpen = true
        check(M.route(mixed, now: now) == .mailApp, "Mail open: script it")
        mixed = base; mixed.gmailCovers = true; mixed.mailUncovered = true; mixed.automationAllowed = false
        check(M.route(mixed, now: now) == .none(.automationNotAllowed), "no Automation, no index: today's report")
        // Gmail only (every Mail account bound): unchanged, Mail is never opened for it.
        mixed = base; mixed.gmailCovers = true; mixed.indexRead = true
        check(M.route(mixed, now: now) == .envelopeIndex, "Gmail only, index read: the index")
        mixed.indexRead = false
        check(M.route(mixed, now: now) == .none(.gmailCovers), "Gmail only, no index: covered")
        // No Gmail: uncovered changes nothing.
        mixed = base; mixed.mailUncovered = true
        check(M.route(mixed, now: now) == .openMail, "no Gmail: open Mail as before")
        mixed.lastRead = ago(10)
        check(M.route(mixed, now: now) == .none(.cacheFresh), "no Gmail, read 10 min ago: fresh as before")

        // Only when the cache is stale.
        f = base; f.lastRead = ago(10)
        check(M.route(f, now: now) == .none(.cacheFresh), "read 10 min ago: fresh")
        f = base; f.lastRead = ago(31)
        check(M.route(f, now: now) == .openMail, "read 31 min ago: stale")

        // At most once every 30 minutes.
        f = base; f.lastOpenedByHarbor = ago(29)
        check(M.route(f, now: now) == .none(.openedRecently), "opened 29 min ago: wait")
        f = base; f.lastOpenedByHarbor = ago(30)
        check(M.route(f, now: now) == .openMail, "opened 30 min ago: may open again")

        // Not within 15 minutes of the person quitting Mail.
        f = base; f.userQuitAt = ago(14)
        check(M.route(f, now: now) == .none(.userQuitRecently), "person quit 14 min ago: leave it")
        f = base; f.userQuitAt = ago(16)
        check(M.route(f, now: now) == .openMail, "person quit 16 min ago: may open")
        check(M.quitWasPerson(harborAskedToQuit: false), "a quit Harbor didn't ask for is the person's")
        check(!M.quitWasPerson(harborAskedToQuit: true), "Harbor's own polite quit isn't the person's")

        // Quit only a Mail Harbor opened, still hidden, in the background, untouched, windowless.
        check(M.quitsAfterReading(openedByHarbor: true, isHidden: true, isActive: false, personTouched: false, visibleWindows: 0),
              "Harbor's hidden Mail: quit")
        check(!M.quitsAfterReading(openedByHarbor: false, isHidden: true, isActive: false, personTouched: false, visibleWindows: 0),
              "the person's Mail: never")
        check(!M.quitsAfterReading(openedByHarbor: true, isHidden: false, isActive: false, personTouched: false, visibleWindows: 0),
              "unhidden: leave it")
        check(!M.quitsAfterReading(openedByHarbor: true, isHidden: true, isActive: true, personTouched: false, visibleWindows: 0),
              "in front: leave it")
        check(!M.quitsAfterReading(openedByHarbor: true, isHidden: true, isActive: false, personTouched: true, visibleWindows: 0),
              "brought forward earlier: leave it")
        check(!M.quitsAfterReading(openedByHarbor: true, isHidden: true, isActive: false, personTouched: false, visibleWindows: 1),
              "a window open: leave it")

        // Outside working hours (weekends included): at most once an hour.
        f = base; f.offHours = true; f.lastOpenedByHarbor = ago(45)
        check(M.route(f, now: now) == .none(.openedRecently), "off-hours, opened 45 min ago: wait")
        f = base; f.offHours = true; f.lastOpenedByHarbor = ago(60)
        check(M.route(f, now: now) == .openMail, "off-hours, opened an hour ago: may open")
        f = base; f.offHours = true; f.indexRead = true; f.lastLiveRead = ago(45)
        check(M.route(f, now: now) == .none(.cacheFresh), "off-hours, live read 45 min ago: still fresh")
        f = base; f.offHours = true; f.indexRead = true; f.lastLiveRead = ago(61)
        check(M.route(f, now: now) == .openMail, "off-hours, live read 61 min ago: open")
        f = base; f.lastOpenedByHarbor = ago(45)
        check(M.route(f, now: now) == .openMail, "working hours, opened 45 min ago: may open")
        let week: Set<Int> = [0, 1, 2, 3, 4]
        check(!M.offHours(start: 540, end: 1020, days: week, minute: 600, weekday: 2), "Wed 10:00: working")
        check(M.offHours(start: 540, end: 1020, days: week, minute: 1080, weekday: 2), "Wed 18:00: off")
        check(M.offHours(start: 540, end: 1020, days: week, minute: 480, weekday: 2), "Wed 08:00: off")
        check(M.offHours(start: 540, end: 1020, days: week, minute: 600, weekday: 5), "Sat 10:00: off")
        check(M.offHours(start: 540, end: 540, days: week, minute: 600, weekday: 2), "no working window: off")
        check(!M.offHours(start: 1320, end: 360, days: [0], minute: 1380, weekday: 0), "night shift Mon 23:00: working")
        check(!M.offHours(start: 1320, end: 360, days: [0], minute: 120, weekday: 1), "night shift Tue 02:00: working")
        check(M.offHours(start: 1320, end: 360, days: [0], minute: 120, weekday: 0), "night shift Mon 02:00: off")
        check(M.offHoursOpenEvery == 3600, "once an hour off-hours")

        // Offline: Mail couldn't fetch, so it isn't opened (and the 30-minute clock isn't spent).
        f = base; f.online = false
        check(M.route(f, now: now) == .none(.offline), "offline: leave Mail closed")
        f = base; f.online = false; f.indexRead = true
        check(M.route(f, now: now) == .none(.offline), "offline with an index read: the index stands")
        f = base; f.online = false; f.mailOpen = true
        check(M.route(f, now: now) == .mailApp, "offline but Mail open: still read it")
        f = base; f.online = false; f.automationAllowed = false
        check(M.route(f, now: now) == .none(.automationNotAllowed), "offline and not allowed: the permission reason")

        // Fetching: done only after fetchIdlePolls idle polls in a row.
        check(!M.fetchSettled([]), "no polls: not settled")
        check(!M.fetchSettled([0]), "one idle poll: not yet")
        check(M.fetchSettled([0, 0]), "two idle polls: settled")
        check(!M.fetchSettled([0, 0, 3]), "fetching again: not settled")
        check(M.fetchSettled([2, 1, 0, 0]), "fetch finished: settled")
        check(!M.fetchSettled([0, nil]), "an unreadable poll isn't idle")
        check(M.fetchWaitOver([nil, nil, nil]), "count never readable: read anyway")
        check(!M.fetchWaitOver([nil, 2, nil]), "fetching, one poll unreadable: keep waiting")
        let t0 = now
        check(!M.indexSettled(openedAt: t0, lastChange: .distantPast, now: t0.addingTimeInterval(25)), "under 30 s: wait")
        check(M.indexSettled(openedAt: t0, lastChange: .distantPast, now: t0.addingTimeInterval(30)), "30 s, index untouched: read")
        check(!M.indexSettled(openedAt: t0, lastChange: t0.addingTimeInterval(50), now: t0.addingTimeInterval(60)),
              "index written 10 s ago: still fetching")
        check(M.indexSettled(openedAt: t0, lastChange: t0.addingTimeInterval(50), now: t0.addingTimeInterval(70)),
              "index quiet 20 s: read")
        check(M.fetchTimeout == 300 && M.fetchIdlePolls == 2, "5-minute fetch cap, two idle polls")

        // A transient closed-read failure keeps the last good read; fixable ones are always shown.
        check(M.closedRetryDelays == [5, 20], "two retries, 5 s then 20 s")
        let good = now.addingTimeInterval(-600)
        check(!M.reportsClosedFailure(kind: "", lastGoodRead: good, now: now, offHours: false),
              "transient failure, good read 10 min ago: stay quiet")
        check(M.reportsClosedFailure(kind: "", lastGoodRead: now.addingTimeInterval(-66 * 60), now: now, offHours: false),
              "good read older than 65 min: report")
        check(!M.reportsClosedFailure(kind: "", lastGoodRead: now.addingTimeInterval(-64 * 60), now: now, offHours: false),
              "good read 64 min ago: still quiet")
        check(M.reportsClosedFailure(kind: "", lastGoodRead: nil, now: now, offHours: false), "no good read yet: report")
        check(M.reportsClosedFailure(kind: "full_disk_access", lastGoodRead: good, now: now, offHours: false),
              "a permission cause is always reported")
        check(M.reportsClosedFailure(kind: "mail_not_configured", lastGoodRead: good, now: now, offHours: true),
              "a fixable cause is reported even off-hours")
        check(!M.reportsClosedFailure(kind: "", lastGoodRead: nil, now: now, offHours: true),
              "off-hours skip never posts a transient error")

        // Mail open is not a live read: the index must have moved since Mail launched.
        let launch = now.addingTimeInterval(-600)
        check(M.indexReadIsLive(launchDate: launch, lastIndexChange: launch.addingTimeInterval(30), online: true),
              "index written after launch: live")
        check(M.indexReadIsLive(launchDate: launch, lastIndexChange: launch, online: true), "written at launch: live")
        check(!M.indexReadIsLive(launchDate: launch, lastIndexChange: launch.addingTimeInterval(-3600), online: true),
              "offline Mail, index older than launch: not live")
        check(!M.indexReadIsLive(launchDate: launch, lastIndexChange: nil, online: true), "no index files: not live")
        check(!M.indexReadIsLive(launchDate: nil, lastIndexChange: now, online: true), "unknown launch: not vouched for")
        check(!M.indexReadIsLive(launchDate: launch, lastIndexChange: launch.addingTimeInterval(30), online: false),
              "written since launch but the Mac is offline: not live")
        check(!M.indexReadIsLive(launchDate: launch, lastIndexChange: now, online: false),
              "a local write while offline does not vouch for a fetch")
        // Only a Mail Harbor started is Harbor's to quit.
        let asked = now
        check(M.launchWasHarborsOwn(launchDate: asked.addingTimeInterval(1), askedAt: asked, wasRunningBefore: false),
              "launched just after the ask: Harbor's own")
        check(M.launchWasHarborsOwn(launchDate: asked, askedAt: asked, wasRunningBefore: false), "launched at the ask: Harbor's own")
        check(!M.launchWasHarborsOwn(launchDate: asked.addingTimeInterval(-2), askedAt: asked, wasRunningBefore: false),
              "launched before the ask: the person's")
        check(!M.launchWasHarborsOwn(launchDate: asked.addingTimeInterval(1), askedAt: asked, wasRunningBefore: true),
              "running just before: the person's")
        check(!M.launchWasHarborsOwn(launchDate: nil, askedAt: asked, wasRunningBefore: false), "no launch date: never quit it")

        // The limits and the words Brief shows.
        check(M.openEvery == 1800 && M.userQuitGrace == 900 && M.staleAfter == 1800 && M.gmailFreshFor == 1800,
              "30-minute rate limit, 15-minute quit grace, 30-minute staleness")
        check(M.readingNote == "Reading Mail…" && M.readingKind == "mail_recaching", "Brief's words and kind")

        // Automation while Mail is closed: macOS says "not running", which must not read as refused.
        let A = MailAutomation.self
        check(A.verdict(status: 0, remembered: nil) == (true, true), "allowed is allowed and remembered")
        check(A.verdict(status: A.procNotFound, remembered: true) == (true, nil), "closed Mail: the last yes stands")
        check(A.verdict(status: A.procNotFound, remembered: false) == (false, nil), "closed Mail: the last no stands")
        check(A.verdict(status: A.procNotFound, remembered: nil) == (false, nil), "never seen: not allowed")
        check(A.verdict(status: A.notPermitted, remembered: true) == (false, false), "a refusal replaces a yes")
        check(A.verdict(status: A.needsConsent, remembered: true) == (false, false), "undecided replaces a yes")
        check(A.whileStarting(status: A.procNotFound) == .wait, "a Mail still starting is waited for")
        check(A.whileStarting(status: 0) == .script && A.whileStarting(status: A.notPermitted) == .stop,
              "allowed scripts, refused stops")

        if failed > 0 { print("MailRecacheChecks: \(failed) of \(count) failed"); exit(1) }
        print("MailRecacheChecks: \(count) checks passed")
    }
}

import Foundation

// Pure checks for what setup still owes the person after the setup window
// (app/Sources/HarborApp/OnboardingFollowUps.swift) and the report's onboarding
// section (DiagnosticReport.withOnboarding). No window, service or notification.
@main
struct OnboardingFollowUpsChecks {
    static func check(_ condition: @autoclosure () -> Bool, _ message: String) {
        precondition(condition(), message)
    }

    static func main() {
        // The first Brief: owed by the last step or Done, asked for once, only with the model.
        check(FirstBrief.asksNow(owed: true, requested: false, canAnswer: true), "Owed and the model answers: ask now")
        check(!FirstBrief.asksNow(owed: true, requested: false, canAnswer: false),
              "Owed without the model: wait for it (a Brief made without it would stand as the day's)")
        check(!FirstBrief.asksNow(owed: true, requested: true, canAnswer: true), "Asked once, never again")
        check(!FirstBrief.asksNow(owed: false, requested: false, canAnswer: true),
              "Setup never reached its last step: nothing is owed")
        check(FirstBrief.owedKey.hasPrefix("harbor.") && FirstBrief.requestedKey.hasPrefix("harbor."),
              "A reset clears both (its prefix sweep)")

        // "Harbor is ready" without notifications.
        let standardKey = ReadyNotice.standardKey
        check(standardKey == "⌥ Space", "The default key as AskShortcut.display writes it")
        check(ReadyNotice.notchLine(askKey: standardKey) == "Harbor is ready. Ask about your day here, or press ⌥ Space any time."
              && ReadyNotice.body(askKey: standardKey) == "Press ⌥ Space and ask about your day.",
              "With the default key, both say exactly what they always did")
        // A changed Ask shortcut is the one taught.
        let customKey = "⌃ ⌥ K"
        check(ReadyNotice.notchLine(askKey: customKey) == "Harbor is ready. Ask about your day here, or press ⌃ ⌥ K any time."
              && ReadyNotice.body(askKey: customKey) == "Press ⌃ ⌥ K and ask about your day.",
              "Both teach the shortcut in use")
        check(!ReadyNotice.notchLine(askKey: customKey).contains("Space"), "Not the old key")
        // Another app owns the key: pressing it does nothing in Harbor, so it is not taught.
        let readyWithoutKey = [ReadyNotice.notchLine(askKey: nil), ReadyNotice.body(askKey: nil)]
        for text in readyWithoutKey {
            check(!text.contains("⌥") && !text.contains("Press") && text.contains("top of"),
                  "No shortcut that isn't Harbor's; the top of the screen instead: \(text.debugDescription)")
            check(text.contains("day"), "It still says what to ask about")
        }
        check(readyWithoutKey[0].hasPrefix("Harbor is ready."), "The notch's line still says Harbor is ready")
        check(ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: standardKey))
              && ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: customKey))
              && ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: "⌘ ⇧ F12"))
              && ReadyNotice.isNotchLine(ReadyNotice.notchLine(askKey: nil)),
              "Every wording, whatever key it names, is known as the ready line, so opening the panel still shortens its stay")
        check(!ReadyNotice.isNotchLine(nil) && !ReadyNotice.isNotchLine("Copied")
              && !ReadyNotice.isNotchLine(ReadyNotice.body(askKey: standardKey))
              && !ReadyNotice.isNotchLine(ReadyNotice.body(askKey: customKey))
              && !ReadyNotice.isNotchLine("Harbor is ready. Ask about your day here, or press  any time.")
              && !ReadyNotice.isNotchLine("Harbor is ready. Ask about your day here, or press ⌥ Space any time. Later"),
              "No notice, any other notice, or a line with no key, is not the ready line")
        check(ReadyNotice.seenFor < ReadyNotice.unseenFor, "Seen, the line goes soon; unseen, it waits")
        for text in [ReadyNotice.notchLine(askKey: standardKey), ReadyNotice.body(askKey: standardKey),
                     ReadyNotice.notchLine(askKey: customKey), ReadyNotice.body(askKey: customKey),
                     SleepPause.pausedLine, SleepPause.stoppedLine] + readyWithoutKey {
            for word in ["engine", "oMLX", "backend", "Smart Search", "Research"] {
                check(!text.contains(word), "No \(word) in \(text.debugDescription)")
            }
        }

        // A closed lid during the download.
        let mb = 1024.0 * 1024
        check(SleepPause.atSleep([]) == nil, "Nothing downloading: nothing to say on wake")
        check(SleepPause.atSleep([(model: "a", state: "completed", bytes: 5_000 * mb),
                                  (model: "b", state: "failed", bytes: 10 * mb)]) == nil,
              "Finished or stopped before sleep: nothing to say on wake")
        check(SleepPause.atSleep([(model: "a", state: "downloading", bytes: 900 * mb)]) == ["a": 900 * mb],
              "Downloading: its bytes, under its model")
        check(SleepPause.atSleep([(model: "a", state: "pending", bytes: 0)]) == ["a": 0],
              "About to start counts as downloading")
        check(SleepPause.atSleep([(model: "a", state: "downloading", bytes: 900 * mb),
                                  (model: "b", state: "pending", bytes: 40 * mb),
                                  (model: "c", state: "completed", bytes: 3_000 * mb)])
              == ["a": 900 * mb, "b": 40 * mb], "Two downloads keep a mark each, never one summed mark")
        let woke = Date(timeIntervalSince1970: 1_000_000)
        let wake = SleepPause.Wake(at: woke, bytesAtSleep: ["a": 900 * mb, "b": 40 * mb])
        check(SleepPause.line(nil, now: .downloading(model: "a", bytes: 900 * mb), at: woke) == nil, "No wake, no line")
        check(SleepPause.line(wake, now: .downloading(model: "a", bytes: 901 * mb), at: woke.addingTimeInterval(5))
              == SleepPause.pausedLine, "Not moving yet: paused, and that it usually carries on by itself")
        check(SleepPause.line(wake, now: .downloading(model: "a", bytes: 950 * mb), at: woke.addingTimeInterval(60)) == nil,
              "Moving again: the progress line says the rest")
        check(SleepPause.line(wake, now: .downloading(model: "b", bytes: 60 * mb), at: woke.addingTimeInterval(60)) == nil,
              "Measured against its own mark: the other download's bytes don't keep the line up")
        check(SleepPause.line(wake, now: .downloading(model: "z", bytes: 0), at: woke.addingTimeInterval(5)) == nil,
              "A download started after the wake was never paused by it")
        check(SleepPause.line(wake, now: .stopped, at: woke.addingTimeInterval(400)) == SleepPause.stoppedLine,
              "Stopped after the wake: say why, beside Try again")
        check(SleepPause.line(wake, now: .other, at: woke.addingTimeInterval(5)) == nil,
              "Finished (or no download any more): nothing to add")
        check(SleepPause.line(wake, now: .downloading(model: "a", bytes: 900 * mb),
                              at: woke.addingTimeInterval(SleepPause.shownFor)) == nil,
              "Half an hour on, the row alone tells it")
        check(!SleepPause.pausedLine.contains("Resume"), "Nothing to press after a sleep: it needs no Resume")
        // Which failed downloads the sleep line may blame the sleep for.
        check(SleepPause.failedTransfer(model: "a", paused: false, wake: wake) == .stopped,
              "A download running at sleep that then failed: the sleep line applies")
        check(SleepPause.failedTransfer(model: "a", paused: true, wake: wake) == .other,
              "A Stop by the person is not the sleep's doing")
        check(SleepPause.failedTransfer(model: "z", paused: false, wake: wake) == .other,
              "A download that started after the wake (not running at sleep) never gets the sleep line")
        check(SleepPause.failedTransfer(model: "a", paused: false, wake: nil) == .other,
              "No wake, nothing to blame")

        // One later offer of Getting to know you after a skip in the window.
        let skipped = Date(timeIntervalSince1970: 2_000_000)
        func holds(_ decided: Bool, _ at: Date?, offered: Bool = false, after seconds: TimeInterval) -> Bool {
            KnowYouSecondOffer.holdsBack(decidedInWindow: decided, decidedAt: at, offered: offered,
                                         now: skipped.addingTimeInterval(seconds))
        }
        check(!holds(false, nil, after: 0), "Never decided in the window: the window holds nothing back")
        check(holds(true, skipped, after: 3600), "Just skipped: no offer yet")
        check(holds(true, skipped, after: KnowYouSecondOffer.wait - 1), "Not before the wait")
        check(!holds(true, skipped, after: KnowYouSecondOffer.wait), "A few days later: one offer may come")
        check(holds(true, skipped, offered: true, after: KnowYouSecondOffer.wait * 10), "Offered once: never again")
        check(holds(true, nil, after: KnowYouSecondOffer.wait * 10), "No date: held back (the app stamps one at launch)")
        check(KnowYouSecondOffer.wait >= 2 * 24 * 3600, "A few days, not the same day")

        // Report a Problem's onboarding section.
        let timeline = ["2026-10-27T09:00:00Z setup window opened", "2026-10-27T09:12:00Z setup finished"]
        let report = DiagnosticReport.withOnboarding(["surface": "chat"], timeline: timeline)
        check(report["onboarding"] as? [String] == timeline && report["surface"] as? String == "chat",
              "The timeline joins the report as its onboarding section")
        check(DiagnosticReport.withOnboarding(["surface": "chat"], timeline: [])["onboarding"] == nil,
              "No setup events: no section")
        check(DiagnosticReport.withOnboarding(["onboarding": ["kept"]], timeline: timeline)["onboarding"] as? [String] == ["kept"],
              "A caller's own onboarding entry is never replaced")
        check(DiagnosticReport.onboardingTimeline().isEmpty, "Unset (outside the app), the section reads nothing")
        let payload = DiagnosticReport.payload(metadata: report, details: nil, note: "", includeDetails: false)
        check(payload["onboarding"] as? [String] == timeline, "Event names and times survive the scrubber")

        print("PASS: onboarding follow-ups — first Brief, ready notice, sleep line, second offer, report section")
    }
}

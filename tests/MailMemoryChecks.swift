// Contract for the Brief's mail suggestions (app/Sources/HarborApp/MailMemory.swift).
// A fake transport stands in for the service: nothing is launched, contacted or added.
// swiftc -parse-as-library app/Sources/HarborApp/MailMemory.swift tests/MailMemoryChecks.swift -o /tmp/<dir>/mail-memory-checks
import Foundation

@main
enum MailMemoryChecks {
    static var failures = 0
    static var total = 0

    static func check(_ ok: Bool, _ label: String) {
        total += 1
        if !ok { failures += 1; print("FAIL: \(label)") }
    }

    static func row(_ id: Int, _ what: String, due: String = "2027-07-02", precision: String = "day",
                    from: String = "Quayside", actions: [String] = ["accept", "dismiss", "open"]) -> [String: Any] {
        ["id": id, "what": what, "due": due, "precision": precision, "quote": "q", "from": from,
         "subject": "Your lease", "message_id": "<lease-1@quayside.example>", "actions": actions]
    }

    @MainActor
    static func main() async {
        // Parsing.
        let parsed = MailSuggestion.parse(["mode": "live", "suggestions": [
            row(1, "Give notice"), row(2, " "), row(3, "Bad date", due: "2027-13-40"), row(4, "No dismiss", actions: ["accept"]),
        ]])
        check(parsed?.mode == "live" && parsed?.items.map(\.id) == [1], "only complete rows: \(parsed?.items.map(\.id) ?? [])")
        check(MailSuggestion.parse(["detail": "x"]) == nil, "an unreadable reply is not an empty list")

        // Labels.
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(identifier: "America/Los_Angeles")!
        let now = cal.date(from: DateComponents(year: 2026, month: 10, day: 26))!
        let us = Locale(identifier: "en_US")
        let item = parsed!.items[0]
        check(item.dueLabel(now: now, calendar: cal, locale: us) == "Fri, Jul 2, 2027", "day label: \(item.dueLabel(now: now, calendar: cal, locale: us))")
        let month = MailSuggestion.parse(["mode": "live", "suggestions": [row(5, "Book cleaning", due: "2026-10-31", precision: "month")]])!.items[0]
        check(month.dueLabel(now: now, calendar: cal, locale: us) == "in October", "month label")
        let week = MailSuggestion.parse(["mode": "live", "suggestions": [row(6, "Send ch. 3", due: "2026-11-08", precision: "week")]])!.items[0]
        check(week.dueLabel(now: now, calendar: cal, locale: us) == "week of Nov 2", "week label: \(week.dueLabel(now: now, calendar: cal, locale: us))")
        // The service's due date is a Gregorian ISO date whatever calendar the person
        // uses: under the Buddhist calendar 2027-07-02 is still Friday 2 July, in 2570 BE
        // (it was read as 2027 BE, centuries earlier, with another weekday).
        var buddhist = Calendar(identifier: .buddhist)
        buddhist.timeZone = cal.timeZone
        let buddhistLabel = item.dueLabel(now: now, calendar: buddhist, locale: us)
        check(buddhistLabel.hasPrefix("Fri, Jul 2") && buddhistLabel.contains("2570"),
              "Buddhist-calendar day label: \(buddhistLabel)")
        check(week.dueLabel(now: now, calendar: buddhist, locale: us) == "week of Nov 2",
              "Buddhist-calendar week label: \(week.dueLabel(now: now, calendar: buddhist, locale: us))")
        check(item.detail == "From Quayside · “Your lease”", "detail")
        let mine = MailSuggestion.parse(["mode": "live", "suggestions": [row(7, "Q4 forecast", from: "you")]])!.items[0]
        check(mine.detail.hasPrefix("From your email"), "own sent mail")
        check(item.mailURL?.absoluteString == "message://%3Clease-1@quayside.example%3E", "message link: \(item.mailURL?.absoluteString ?? "nil")")
        let unicode = MailSuggestion(id: 10, what: "x", due: "2027-01-01", precision: "day", quote: "", from: "", subject: "",
                                     messageID: "<café-1@exämple.example>")
        check(unicode.mailURL?.absoluteString == "message://%3Ccaf%C3%A9-1@ex%C3%A4mple.example%3E",
              "a non-ASCII Message-ID is percent-encoded: \(unicode.mailURL?.absoluteString ?? "nil")")
        let odd = MailSuggestion(id: 11, what: "x", due: "2027-01-01", precision: "day", quote: "", from: "", subject: "",
                                 messageID: "<a/b?c#d+e=f$g@h.example>")
        check(odd.mailURL?.absoluteString == "message://%3Ca%2Fb%3Fc%23d+e=f$g@h.example%3E", "reserved characters: \(odd.mailURL?.absoluteString ?? "nil")")
        let noID = MailSuggestion(id: 9, what: "x", due: "2027-01-01", precision: "day", quote: "", from: "", subject: "", messageID: "")
        check(noID.mailURL == nil, "no Message-ID, no link")

        // The model, through a fake service.
        var requests: [URLRequest] = []
        var replies: [(Int, [String: Any])] = []
        let transport: (URLRequest) async throws -> (Data, URLResponse) = { request in
            requests.append(request)
            let (status, body) = replies.isEmpty ? (500, [:]) : replies.removeFirst()
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: nil)!
            return (try JSONSerialization.data(withJSONObject: body), response)
        }
        let model = MailMemoryModel(baseURL: URL(string: "http://127.0.0.1:1/")!, transport: transport)
        replies = [(200, ["mode": "shadow", "suggestions": [row(1, "Give notice")]])]
        await model.refresh()
        check(model.mode == "shadow" && model.suggestions.isEmpty, "shadow shows nothing even if rows arrive")
        replies = [(200, ["mode": "live", "suggestions": [row(1, "Give notice"), row(2, "Pay tax")]])]
        await model.refresh()
        check(model.suggestions.map(\.id) == [1, 2], "live shows rows")
        replies = [(500, [:])]
        await model.refresh()
        check(model.suggestions.map(\.id) == [1, 2], "a failed read keeps what was shown")

        // Why Mail couldn't be read, for Settings.
        check(model.readError == nil, "no error recorded, none shown")
        replies = [(200, ["mode": "live", "suggestions": [], "health": ["last_error": "no_mail_index", "last_error_at": 1234.0]])]
        await model.refresh()
        let diskAccess: String = {
            let v = ProcessInfo.processInfo.operatingSystemVersion
            return (v.majorVersion > 27 || (v.majorVersion == 27 && v.minorVersion >= 4))
                ? "Files & Folders" : "Full Disk Access"
        }()
        check(model.readError?.contains("Apple Mail isn't set up") == true && model.readError?.contains(diskAccess) == false,
              "no index says Mail has no account, not \(diskAccess): \(model.readError ?? "nil")")
        check(MailSuggestion.readError(["health": ["last_error": "no_mail_access"]])?.contains(diskAccess) == true
              && MailSuggestion.readError(["health": ["last_error": "no_mail_access"]])?.contains("quit Harbor and open it again") == true,
              "a refused Mail folder points at \(diskAccess) and a reopen")
        replies = [(200, ["mode": "live", "suggestions": [], "health": ["last_error": NSNull(), "last_ok_at": 1300.0]])]
        await model.refresh()
        check(model.readError == nil, "a later good read clears it")
        check(MailSuggestion.readError(["health": ["last_error": "unexpected:KeyError"]])
              == "Couldn't read Mail: something went wrong (KeyError). Harbor tries again in 15 minutes.", "a crash names its type")
        check(MailSuggestion.readError(["health": ["last_error": "other"]]) == "Couldn't read Mail. Harbor tries again in 15 minutes.",
              "an unrecognised app error shows no code")
        check(MailSuggestion.readError(["stats": ["last_error": "no_mail_index"]]) == nil, "only health is read")
        check(MailSuggestion.readError(["health": ["last_error": "unsupported_schema"]])?.contains("can't read yet") == true,
              "an unknown Mail format says so")
        check(MailSuggestion.readError(["health": ["last_error": "index_timeout"]])?.contains("too long") == true, "timeout")
        check(MailSuggestion.readError(["health": ["last_error": "body_timeout"]])
              == "Couldn't read one email in time; Harbor moves on and tries it again later.",
              "one slow email never claims a 15-minute retry")
        check(MailSuggestion.readError(["health": ["last_error": "weird"]]) == "Couldn't read Mail (weird). Harbor tries again in 15 minutes.",
              "an unknown code is shown as is")
        check(MailSuggestion.readError(["health": ["last_error": ""]]) == nil && MailSuggestion.readError(nil) == nil, "empty is no error")
        replies = [(200, ["mode": "live", "suggestions": [row(1, "Give notice"), row(2, "Pay tax")]])]
        await model.refresh()

        check(MailSuggestion.confirmation(["decision": "accepted", "where": "harbor_only"], what: "Pay tax")
              == "Saved “Pay tax” in Harbor; Apple Reminders didn't take it.", "a Harbor-only reminder never claims Reminders")
        check(MailSuggestion.confirmation(["decision": "already_on_file"], what: "Pay tax")
              == "“Pay tax” is already in Reminders or Calendar.", "already on file")
        replies = [(200, ["ok": true, "decision": "accepted", "where": "apple_reminders"]),
                   (200, ["mode": "live", "suggestions": [row(2, "Pay tax")]])]
        await model.accept(model.suggestions[0])
        let post = requests[requests.count - 2]
        check(post.httpMethod == "POST" && post.url?.path == "/assistant/mail_memory/accept"
              && post.value(forHTTPHeaderField: "Content-Type") == "application/json", "accept request")
        check(((try? JSONSerialization.jsonObject(with: post.httpBody ?? Data())) as? [String: Int]) == ["id": 1], "accept body")
        check(model.suggestions.map(\.id) == [2] && model.confirmation == "Added “Give notice” to Reminders.", "accepted")

        replies = [(503, ["detail": "Harbor's app isn't connected; nothing was added."])]
        await model.accept(model.suggestions[0])
        check(model.failures[2] == "Harbor's app isn't connected; nothing was added." && model.suggestions.count == 1,
              "a refusal says why and keeps the row")
        replies = [(200, ["ok": true, "decision": "dismissed"]), (200, ["mode": "live", "suggestions": []])]
        await model.dismiss(model.suggestions[0])
        check(model.suggestions.isEmpty && model.failures.isEmpty && model.answering == nil, "dismissed")

        // A confirmation is said once: a refresh more than 8 seconds later clears it.
        var clockNow = Date(timeIntervalSince1970: 1_000_000)
        let timed = MailMemoryModel(baseURL: URL(string: "http://127.0.0.1:1/")!, transport: transport, clock: { clockNow })
        replies = [(200, ["mode": "live", "suggestions": [row(1, "Give notice"), row(2, "Pay tax")]])]
        await timed.refresh()
        replies = [(200, ["ok": true, "decision": "accepted"]),
                   (200, ["mode": "live", "suggestions": [row(2, "Pay tax")]])]
        await timed.accept(timed.suggestions[0])
        check(timed.confirmation == "Added “Give notice” to Reminders.", "confirmation survives its own refresh")
        clockNow += 5
        replies = [(200, ["mode": "live", "suggestions": [row(2, "Pay tax")]])]
        await timed.refresh()
        check(timed.confirmation != nil, "a refresh within 8 seconds keeps the confirmation")
        clockNow += 4
        replies = [(200, ["mode": "live", "suggestions": [row(2, "Pay tax")]])]
        await timed.refresh()
        check(timed.confirmation == nil, "a refresh after 8 seconds clears the confirmation")

        // The Settings switch.
        let fresh = MailMemoryModel(baseURL: URL(string: "http://127.0.0.1:1/")!, transport: transport)
        check(!fresh.known, "nothing known before the service answers")
        replies = [(200, ["ok": true, "mode": "shadow"]), (200, ["mode": "shadow", "suggestions": []])]
        await model.setMode("shadow")
        let put = requests[requests.count - 2]
        check(put.httpMethod == "PUT" && put.url?.path == "/assistant/mail_memory/settings"
              && ((try? JSONSerialization.jsonObject(with: put.httpBody ?? Data())) as? [String: String]) == ["mode": "shadow"],
              "mode request")
        check(model.mode == "shadow" && model.known && model.modeStatus == nil, "mode changed")
        let sent = requests.count
        await model.setMode("everything")
        check(requests.count == sent, "an unknown mode is never sent")
        replies = [(409, ["detail": "x"])]
        await model.setMode("live")
        check(model.mode == "shadow" && model.modeStatus == "Couldn't change it. Try again.", "a refused change keeps the mode")

        // Learn facts about me from mail: the switch, and Forget what Harbor learned from mail.
        check(fresh.factsEnabled == nil, "the facts switch is unknown before the service answers")
        let untouched = requests.count
        await fresh.setFacts(false)
        let early = await fresh.forgetFromMail()
        check(requests.count == untouched && !early, "nothing is sent before the service has answered once")
        replies = [(200, ["mode": "live", "suggestions": [], "facts": ["enabled": true]])]
        await model.refresh()
        check(model.factsEnabled == true, "facts.enabled is read from the service's reply")
        replies = [(200, ["mode": "live", "suggestions": []])]
        await model.refresh()
        check(model.factsEnabled == nil, "a reply that doesn't say leaves the switch unknown, not off")
        replies = [(200, ["ok": true, "enabled": false]),
                   (200, ["mode": "live", "suggestions": [], "facts": ["enabled": false]])]
        await model.setFacts(false)
        let factsPut = requests[requests.count - 2]
        check(factsPut.httpMethod == "PUT" && factsPut.url?.path == "/assistant/mail_memory/facts", "facts switch request")
        check(factsPut.value(forHTTPHeaderField: "Content-Type") == "application/json", "facts switch is the app's own JSON")
        let factsBody = (try? JSONSerialization.jsonObject(with: factsPut.httpBody ?? Data())) as? [String: Bool]
        check(factsBody == ["enabled": false], "facts switch body")
        check(model.factsEnabled == false && model.factsStatus == nil, "facts switched off")
        check(!model.factsChanging, "the facts switch is free again")
        replies = [(500, [:])]
        await model.setFacts(true)
        check(model.factsEnabled == false && model.factsStatus == MailFactsText.changeFailed,
              "a refused switch keeps what the service last said")

        replies = [(200, ["ok": true, "forgotten": 3, "enabled": false]),
                   (200, ["mode": "live", "suggestions": [], "facts": ["enabled": false]])]
        let forgot = await model.forgetFromMail()
        let forgetPost = requests[requests.count - 2]
        check(forgetPost.httpMethod == "POST" && forgetPost.url?.path == "/assistant/mail_memory/forget_facts", "forget request")
        check(forgetPost.value(forHTTPHeaderField: "Content-Type") == "application/json", "forget is the app's own JSON")
        let forgetBody = String(data: forgetPost.httpBody ?? Data(), encoding: .utf8)
        check(forgetBody == "{}", "forget sends an empty object")
        check(forgot && model.factsEnabled == false, "forgot, and learning facts from mail is off")
        check(model.factsStatus == MailFactsText.forgot && !model.factsChanging, "forgetting says what it did")
        replies = [(503, ["detail": "x"]),
                   (200, ["mode": "live", "suggestions": [], "facts": ["enabled": true]])]
        let failedForget = await model.forgetFromMail()
        check(!failedForget && model.factsStatus == MailFactsText.forgetFailed, "a failed forget says so")
        check(model.factsEnabled == true, "after a failed forget the switch shows what the service now says")
        // The service's ok is about the facts alone: an erase that left the attachment
        // text (or the writing style) is never called Forgotten.
        replies = [(200, ["ok": true, "forgotten": 2, "enabled": false, "complete": false,
                          "attachment_text": "failed", "attachment_reading": "off", "writing_style": "erased"]),
                   (200, ["mode": "live", "suggestions": [], "facts": ["enabled": false]])]
        let partly = await model.forgetFromMail()
        check(!partly && model.factsEnabled == false && !model.factsChanging, "a partial forget still turns learning off")
        check(model.factsStatus == "Forgot the facts, and learning facts from mail is now off, but Harbor couldn't erase "
              + "the text it kept from attachments. Try again.",
              "a partial forget names what is left: \(model.factsStatus ?? "nil")")
        check(MailFactsText.forgotPartly(attachmentText: false, writingStyle: true, readerOn: false)
              == "Forgot the facts, and learning facts from mail is now off, but Harbor couldn't erase "
              + "the writing style it learned from your sent mail. Try again.", "the writing style left")
        check(MailFactsText.forgotPartly(attachmentText: false, writingStyle: false, readerOn: true)
              == "Forgot the facts, and learning facts from mail is now off, but attachment reading is still on. Try again.",
              "the attachment reader left on")
        check(MailFactsText.forgotPartly(attachmentText: false, writingStyle: false, readerOn: false)
              == "Forgot the facts, and learning facts from mail is now off, but Harbor couldn't erase "
              + "everything else it learned from mail. Try again.", "an unnamed part left")
        replies = [(200, ["ok": true, "forgotten": 0, "enabled": false, "complete": true]),
                   (200, ["mode": "live", "suggestions": [], "facts": ["enabled": false]])]
        let whole = await model.forgetFromMail()
        check(whole && model.factsStatus == MailFactsText.forgot, "a complete forget says Forgotten")

        check(MailFactsText.caption(known: false, enabled: nil, mode: "live") == "Checking…", "facts caption before the service answers")
        check(MailFactsText.caption(known: true, enabled: nil, mode: "live").contains("didn't say"), "facts caption when the service didn't say")
        check(MailFactsText.caption(known: true, enabled: false, mode: "live").hasPrefix("Off."), "facts caption when off")
        check(MailFactsText.caption(known: true, enabled: true, mode: "live").contains("stay on this Mac"), "facts caption when on")
        check(MailFactsText.caption(known: true, enabled: true, mode: "shadow").contains("Record only"), "facts caption in record-only")
        check(MailFactsText.caption(known: true, enabled: true, mode: "off").contains("nothing is read"),
              "facts caption never claims learning while mail suggestions are off")
        check(MailFactsText.forgetMessage.contains("attachments") && MailFactsText.forgetMessage.contains("turns off learning"),
              "the forget question names the attachment text and the switch it turns off")

        // What the service held back or couldn't check is counted, and the held list is reachable.
        let counts = MailMemoryModel(baseURL: URL(string: "http://127.0.0.1:1/")!, transport: transport)
        replies = [(200, ["mode": "live", "suggestions": [row(1, "Give notice")]])]
        await counts.refresh()
        check(counts.heldRecent == 0 && counts.unchecked == 0 && !counts.checkFailed,
              "an older service that sends no counts shows none")
        var overdueRow = row(3, "Pay the water bill", due: "2026-10-01")
        overdueRow["overdue"] = true
        replies = [(200, ["mode": "live", "suggestions": [overdueRow, row(1, "Give notice")],
                          "stats": ["held_recent": 2, "unchecked": 1]])]
        await counts.refresh()
        check(counts.heldRecent == 2 && counts.unchecked == 1, "held_recent and unchecked are read from stats")
        check(counts.suggestions.first?.overdue == true && counts.suggestions.last?.overdue == false, "overdue is decoded")
        check(MailMemoryText.dueLine(counts.suggestions[0]).hasPrefix("Overdue · "), "an overdue row says so in words")
        replies = [(200, ["mode": "live", "suggestions": [], "stats": ["held_recent": "x", "unchecked": true]])]
        await counts.refresh()
        check(counts.heldRecent == 0 && counts.unchecked == 0, "odd counts are none")
        replies = [(200, ["mode": "shadow", "suggestions": [], "stats": ["held_recent": 4, "unchecked": 3]])]
        await counts.refresh()
        check(counts.heldRecent == 0 && counts.unchecked == 0, "nothing is counted while suggestions are not shown")
        check(MailMemoryText.held(1) == "1 possible deadline not shown" && MailMemoryText.held(3) == "3 possible deadlines not shown",
              "held line is plural-correct")
        check(MailMemoryText.unchecked(1) == "1 email could not be checked for deadlines"
              && MailMemoryText.unchecked(2) == "2 emails could not be checked for deadlines", "unchecked line is plural-correct")

        var heldRow = row(8, "Renew the parking permit")
        heldRow["held"] = true
        check(counts.heldLoad == .idle && counts.held.isEmpty, "the held list waits until asked for")
        replies = [(200, ["mode": "live", "suggestions": [], "stats": ["held_recent": 1]])]
        await counts.refresh()
        replies = [(500, [:])]
        await counts.loadHeld()
        check(requests.last?.url?.path == "/assistant/mail_memory/held" && requests.last?.httpMethod == "GET", "held request")
        check(counts.heldLoad == .failed && counts.held.isEmpty, "a failed held read says so, never an empty list")
        replies = [(200, ["held": [heldRow]])]
        await counts.loadHeld()
        check(counts.heldLoad == .loaded && counts.held.map(\.id) == [8] && counts.held[0].held, "held rows load")
        replies = [(200, ["ok": true, "decision": "accepted"]),
                   (200, ["mode": "live", "suggestions": [], "stats": ["held_recent": 0]])]
        await counts.accept(counts.held[0])
        check(requests[requests.count - 2].url?.path == "/assistant/mail_memory/accept", "a held row is added with the same call")
        check(counts.held.isEmpty && counts.heldRecent == 0, "an added held row leaves the list")

        // A failed check is shown, not read as nothing found.
        replies = [(500, [:])]
        await counts.refresh()
        check(counts.checkFailed && counts.fetchFailed, "a refresh with no answer is a failed check")
        replies = [(200, ["mode": "live", "suggestions": [], "health": ["last_error": "no_mail_index"]])]
        await counts.refresh()
        check(counts.checkFailed && !counts.fetchFailed && counts.mailReadFailed, "a failed read of Mail is a failed check")
        replies = [(200, ["mode": "live", "suggestions": [], "health": ["last_error": "body_timeout"]])]
        await counts.refresh()
        check(!counts.checkFailed, "one slow email is not a failed check")

        // Try again asks the service to read Mail now, then shows what that read found.
        replies = [(200, ["ok": true, "started": true]),
                   (200, ["mode": "live", "suggestions": [], "health": ["last_error": "no_mail_access"]])]
        await counts.retry(settle: 0)
        check(requests[requests.count - 2].url?.path == "/assistant/mail_memory/retry"
              && requests[requests.count - 2].httpMethod == "POST"
              && requests[requests.count - 2].value(forHTTPHeaderField: "Content-Type") == "application/json",
              "Try again posts the retry first")
        check(requests[requests.count - 1].url?.path == "/assistant/mail_memory" && counts.checkFailed
              && counts.readError?.contains(diskAccess) == true, "then reloads and shows the new reason")
        replies = [(404, [:]), (200, ["mode": "live", "suggestions": []])]
        await counts.retry(settle: 0)
        check(!counts.checkFailed, "an older service without the retry route still reloads")
        // The reason is shown under the line, never a repeat of it.
        check(MailMemoryText.failureReason(MailMemoryText.checkFailed) == nil, "no reason line that repeats the headline")
        check(MailMemoryText.failureReason("Apple Mail isn't set up on this Mac.") == "Apple Mail isn't set up on this Mac.",
              "a real reason is shown")

        if failures > 0 { print("\(failures) failure(s)"); exit(1) }
        print("MailMemory: \(total) checks passed")
    }
}

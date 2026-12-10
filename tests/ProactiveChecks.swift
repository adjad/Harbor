// Contract for decoding `workspace.proactive` (app/Sources/HarborApp/ProactiveModels.swift)
// and its pure presentation rules. Pure logic: never launches Harbor or contacts its service.
import Foundation

@main
struct ProactiveChecks {
    static func main() {
        var count = 0
        func check(_ condition: Bool, _ message: String) {
            count += 1
            if !condition { fputs("FAIL: \(message)\n", stderr); exit(1) }
        }
        func decode(_ json: String) -> ProactiveState? {
            try? JSONDecoder().decode(ProactiveState.self, from: Data(json.utf8))
        }
        struct Workspace: Decodable { var proactive: ProactiveState? = nil }
        func workspace(_ json: String) -> Workspace? {
            try? JSONDecoder().decode(Workspace.self, from: Data(json.utf8))
        }

        // The contract's full shape.
        let full = decode("""
        {"state":"ready","as_of":1700000000,"progress":{"done":12,"total":40},
         "accounts":["me","judge@gmail.com"],"summary":"A steady day.",
         "cards":[{"id":"c1","meta":"Overdue · 3 days · Mail","title":"Reply to Dana","body":"I checked…","why":"Asked twice",
                   "account":"me","sources":[{"kind":"mail","ref":"m1","who":"Dana","quote":"coffee?"}],
                   "action":{"method":"email_reply","button":"Reply & add to calendar?","draft":"Hi Dana","recipient":"dana@x.com",
                             "event":{"start":1},"envelope":{"opaque":true}}}],
         "todos":[{"id":"t1","title":"Coffee chat","source":"mail","account":"me","who":"Dana","quote":"coffee?",
                   "due_ts":1700003600,"due_label":"3 PM","kind":"event","done":false,"card_id":"c1"},
                  {"id":"t2","title":"Call Mom","source":"messages","account":"","who":"Mom","quote":"tmrw",
                   "due_ts":null,"due_label":"Tomorrow","kind":"call","done":true,"card_id":null}],
         "threads":[{"id":"h1","source":"mail","account":"judge@gmail.com","who":"Team","title":"Judging","summary":"Noon in Hall B",
                     "needs_reply":false,"received_ts":1700000000,"reply_ref":{"message_id":"<g1>","account":"judge@gmail.com","account_id":7}},
                    {"id":"h2","source":"messages","account":"","who":"Mom","title":"","summary":"Talk tmrw",
                     "needs_reply":true,"received_ts":1600000000,"reply_ref":"msg"}]}
        """)
        check(full != nil, "the contract decodes")
        guard let full else { exit(1) }
        check(full.state == "ready" && !full.isWorking && !full.isUnavailable && full.asOf == 1_700_000_000, "state")
        check(full.progress == .init(done: 12, total: 40) && full.progressLabel == "Reading 12 of 40…"
              && full.progressFraction == 0.3, "progress: \(full.progressLabel)")
        check(full.accounts == ["me", "judge@gmail.com"] && full.summary == "A steady day.", "accounts and summary")
        let card = full.cards.first
        check(card?.metaLine == "OVERDUE · 3 DAYS · MAIL" && card?.title == "Reply to Dana" && card?.sources.first?.quote == "coffee?",
              "a card's meta line is caps: \(card?.metaLine ?? "")")
        check(card?.action?.method == "email_reply" && card?.action?.label == "Reply & add to calendar?"
              && card?.action?.draft == "Hi Dana" && card?.action?.recipient == "dana@x.com" && card?.action?.sendsDraft == true,
              "a card's action, ignoring the opaque envelope and event")
        check(full.todos.count == 2 && full.todos[0].dueTs == 1_700_003_600 && full.todos[0].cardID == "c1"
              && full.todos[1].dueTs == nil && full.todos[1].done && full.todos[1].cardID == nil, "to-dos")
        check(full.todos[0].dayInput == DayTodoInput(id: "t1", title: "Coffee chat", source: "mail", who: "Dana",
                                                     due: 1_700_003_600, dueLabel: "3 PM", kind: "event", done: false),
              "a to-do as the Day takes it")
        check(full.threads.count == 2 && full.threads[0].canReply && !full.threads[1].canReply
              && full.threads[0].replyRef == ["message_id": "<g1>", "account": "judge@gmail.com", "account_id": "7"]
              && full.threads[0].replyAccount == "judge@gmail.com" && full.threads[0].reference == "<g1>",
              "reply_ref decodes as a string map; only mail threads with a message id reply")

        // Absent, null and malformed never fail the workspace.
        check(workspace("{}").map { $0.proactive == nil } == true, "an older service sends no proactive")
        check(workspace(#"{"proactive":null}"#).map { $0.proactive == nil } == true, "null is none")
        let odd = workspace(#"{"proactive":"soon"}"#)?.proactive
        check(odd != nil && odd!.isUnavailable && odd!.cards.isEmpty, "a non-object reads as unavailable, not an error")
        let partial = decode("""
        {"state":"working","cards":[{"id":"ok","title":"Fine"},{"title":"no id"},7,{"id":3,"title":"numeric id",
         "action":"oops"}],"todos":[{"id":"a"},{"id":"b","title":"Has title","due_ts":"tomorrow","done":"yes"}],
         "threads":{"not":"a list"},"accounts":["x@y.z",5,""],"progress":{"done":"many"}}
        """)
        check(partial?.isWorking == true, "partial: working")
        // Catching up after a long absence (return_refresh): only a real true counts.
        check(full.updating == false && partial?.updating == false, "updating defaults to false")
        check(decode(#"{"state":"ready","updating":true}"#)?.updating == true, "updating decodes")
        check(decode(#"{"state":"ready","updating":"yes"}"#)?.updating == false, "a wrong-typed updating is false")
        check(partial?.cards.map(\.id) == ["ok", "3"] && partial?.cards[1].action == nil,
              "bad cards are skipped, a numeric id is kept, a bad action is dropped: \(partial?.cards.map(\.id) ?? [])")
        check(partial?.todos.map(\.id) == ["b"] && partial?.todos[0].dueTs == nil && partial?.todos[0].done == false,
              "a to-do needs a title; wrong-typed fields fall back")
        check(partial?.threads.isEmpty == true && partial?.accounts == ["x@y.z"], "a non-list and stray values are dropped")
        check(partial?.progress == .init(done: 0, total: 0) && partial?.progressLabel == "Reading your mail and texts…"
              && partial?.progressFraction == nil, "unknown progress has no count")

        let bare = decode(#"{"threads":[{"id":"z","source":"mail","reply_ref":"<m1>"}],"cards":[{"id":"k","reply_ref":{"message_id":"<m2>"}}]}"#)
        check(bare?.threads.first?.replyRef == ["message_id": "<m1>"] && bare?.cards.first?.replyRef == ["message_id": "<m2>"],
              "a bare string reference is the message id; cards carry one too")

        // Accounts: untagged items belong to the first (the person's own).
        let mine = full.only("me"), judge = full.only("judge@gmail.com"), all = full.only(nil)
        check(mine.cards.count == 1 && mine.todos.count == 2 && mine.threads.map(\.id) == ["h2"], "my account keeps untagged items")
        check(judge.cards.isEmpty && judge.todos.isEmpty && judge.threads.map(\.id) == ["h1"], "the judge's account is only theirs")
        check(all == full, "All shows everything")
        check(full.belongs("JUDGE@gmail.com", to: "judge@gmail.com"), "accounts compare without case")
        check(full.chipName("judge@gmail.com") == "judge"
              && ProactiveState(accounts: ["a@x.com", "a@y.com"]).chipName("a@x.com") == "a@x.com",
              "chip names are short unless two clash")

        // Order: open to-dos soonest first, undated last, done at the bottom; replies first, newest first.
        let order = ProactiveState(todos: [
            .init(id: "1", title: "undated", source: "mail"),
            .init(id: "2", title: "done", source: "mail", dueTs: 5, done: true),
            .init(id: "3", title: "later", source: "mail", dueTs: 20),
            .init(id: "4", title: "soon", source: "mail", dueTs: 10),
        ], threads: [
            .init(id: "a", source: "mail", needsReply: false, receivedTs: 30),
            .init(id: "b", source: "mail", needsReply: true, receivedTs: 10),
            .init(id: "c", source: "mail", needsReply: true, receivedTs: 20),
        ])
        check(order.orderedTodos.map(\.id) == ["4", "3", "1", "2"], "to-do order: \(order.orderedTodos.map(\.id))")
        check(order.orderedThreads.map(\.id) == ["c", "b", "a"], "thread order: \(order.orderedThreads.map(\.id))")

        // Button words never come back empty.
        check(ProactiveCard.Action(method: "reminder").label == "Add the reminder?"
              && ProactiveCard.Action(method: "read", button: "  ").label == "Got it", "fallback button words")
        check(ProactiveCard(id: "x", sources: [.init(kind: "messages")]).metaLine == "TEXTS"
              && ProactiveCard(id: "y").metaLine == "BEFORE YOU ASK", "fallback meta lines")
        // A "Harbor did this" card says who acted, and its button is a plain Undo, not a question.
        let did = try? JSONDecoder().decode(ProactiveCard.self, from: Data("""
            {"id":"card:d","meta":"ADDED · CALENDAR","title":"Added Dinner with Maya to your calendar",
             "action":{"method":"undo_add","button":"Undo?"}}
            """.utf8))
        check(did?.harborDidThis == true && did?.metaLine == "HARBOR DID THIS · CALENDAR"
              && did?.action?.undoLabel == "Undo", "a done card's meta line: \(did?.metaLine ?? "")")
        check(ProactiveCard.didThisLine("ADDED · REMINDER") == "HARBOR DID THIS · REMINDER"
              && ProactiveCard.didThisLine("") == "HARBOR DID THIS"
              && ProactiveCard.didThisLine("REMINDER") == "HARBOR DID THIS · REMINDER"
              && ProactiveCard.didThisLine("done") == "HARBOR DID THIS"
              && ProactiveCard(id: "z").harborDidThis == false, "done-card meta line fallbacks")
        check(ProactiveThread(id: "m", source: "mail", title: "Subject", replyRef: ["message_id": "r"]).canReply
              && !ProactiveThread(id: "m", source: "mail", replyRef: ["account": "a"]).canReply
              && ProactiveThread(id: "m", source: "mail", title: "Subject").line == "Subject", "threads")

        // What the service said.
        check(ProactiveOutcome.parse(Data(#"{"ok":true}"#.utf8)).ok, "ok")
        check(ProactiveOutcome.parse(Data("{}".utf8)).ok, "a bare 2xx is ok")
        let failed = ProactiveOutcome.parse(Data(#"{"ok":false,"error":"Mail isn't set up"}"#.utf8))
        check(!failed.ok && failed.message == "Mail isn't set up", "a refused fire keeps the card, with the reason")
        check(!ProactiveOutcome.parse(Data(#"{"error":"send_unavailable"}"#.utf8)).ok, "an error alone is a failure")
        let handed = ProactiveOutcome.parse(Data(#"{"ok":true,"result":"open_in_calendar","detail":"Finish in Calendar"}"#.utf8))
        check(handed.ok && handed.handoff == "open_in_calendar" && handed.message == "Finish in Calendar", "a handoff")
        check(ProactiveOutcome.parse(Data(#"{"ok":true,"open_url":"https://mail.google.com/"}"#.utf8)).url == "https://mail.google.com/",
              "an Open in Gmail handoff")
        check(!ProactiveOutcome.parse(Data("not json".utf8)).ok == false, "unparseable 2xx is ok (no error named)")

        // A reply that wasn't sent: the card shows the service's sentence, never
        // its code, and what it offers next follows the status.
        let confirm = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"confirm","error":"recipients_changed","result":"Mail will send this to a@b.c. Tap Send to confirm.","recipient":"a@b.c"}"#.utf8))
        check(!confirm.ok && confirm.status == "confirm" && confirm.message == "Mail will send this to a@b.c. Tap Send to confirm.",
              "a recipient change reads as its sentence: \(confirm.message)")
        check(confirm.refusal(method: "email_reply") == .confirm("Mail will send this to a@b.c. Tap Send to confirm."),
              "a recipient change keeps Send, for a fresh tap")
        let unconfirmed = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"unknown","error":"unconfirmed","result":"Mail didn't confirm the reply. Check Mail before trying again."}"#.utf8))
        check(unconfirmed.message == "Mail didn't confirm the reply. Check Mail before trying again."
              && unconfirmed.refusal(method: "email_reply") == .unconfirmed(unconfirmed.message),
              "an unconfirmed send reads as its sentence and offers no second Send: \(unconfirmed.message)")
        let locked = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"locked","error":"Check Messages before sending again: the last send wasn't confirmed."}"#.utf8))
        check(locked.refusal(method: "text_reply") == .unconfirmed("Check Messages before sending again: the last send wasn't confirmed."),
              "a locked card offers no second Send")
        let crashed = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"unknown","error":"KeyError"}"#.utf8))
        check(crashed.message.isEmpty
              && crashed.refusal(method: "email_reply") == .unconfirmed("Harbor couldn't confirm the reply. Check Mail before trying again.")
              && crashed.refusal(method: "text_reply") == .unconfirmed("Harbor couldn't confirm the text. Check Messages before trying again."),
              "a bare code is never shown; an unknown reply says where to check")
        let refused = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"refused","error":"prepare_failed","result":"Mail couldn't prepare this reply. Nothing was sent."}"#.utf8))
        check(refused.refusal(method: "email_reply") == .retry("Mail couldn't prepare this reply. Nothing was sent."),
              "a refused reply can be tried again, with the reason")
        let unsentText = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"failed","error":"The text wasn't sent. Try again.","result":"(the message was NOT sent: unknown error)"}"#.utf8))
        check(unsentText.message == "The text wasn't sent. Try again.", "a sentence in error wins over the send tool's own line")
        check(ProactiveOutcome.parse(Data(#"{"ok":false,"error":"send_unavailable","result":"open_in_mail"}"#.utf8))
                .refusal(method: "email_reply") == .retry("That didn't go through. Try again."),
              "neither a code nor a handoff token is shown")
        check(ProactiveOutcome.parse(Data(#"{"ok":false,"status":"unknown","error":"Native result was not confirmed"}"#.utf8))
                .refusal(method: "reminder") == .retry("Native result was not confirmed"),
              "only a reply is ever held back from a second try")
        check(handed.message == "Finish in Calendar"
              && ProactiveOutcome.parse(Data(#"{"ok":true,"status":"sent","result":"Reply sent to a@b.c."}"#.utf8)).message.isEmpty,
              "a success never takes its words from result")
        // "Reply & add to calendar?": the reply went out, the hold didn't. The send stands (ok),
        // and the card says the hold is missing instead of "Done".
        let holdFailed = ProactiveOutcome.parse(Data(#"{"ok":true,"status":"sent","result":"Sent.","event":{"ok":false,"status":"blocked"}}"#.utf8))
        check(holdFailed.ok && holdFailed.eventFailed && holdFailed.doneLine(handedBack: false) == ProactiveOutcome.holdFailedLine
                && holdFailed.doneLine(handedBack: false) != "Done",
              "a reply whose calendar hold failed never says Done: \(holdFailed.doneLine(handedBack: false))")
        check(ProactiveOutcome.parse(Data(#"{"ok":true,"status":"sent","detail":"Sent to Dana.","event":{"ok":false}}"#.utf8))
                .doneLine(handedBack: false) == ProactiveOutcome.holdFailedLine, "not even with a sentence of its own")
        let holdAdded = ProactiveOutcome.parse(Data(#"{"ok":true,"status":"sent","event":{"ok":true,"status":"created"}}"#.utf8))
        check(!holdAdded.eventFailed && holdAdded.doneLine(handedBack: false) == "Done", "a hold that was added is just Done")
        check(!ProactiveOutcome.parse(Data(#"{"ok":true,"event":null}"#.utf8)).eventFailed
                && !ProactiveOutcome.parse(Data(#"{"ok":true,"event":{"status":"blocked"}}"#.utf8)).eventFailed
                && !ProactiveOutcome.parse(Data(#"{"ok":true,"event":"no"}"#.utf8)).eventFailed,
              "only an event that says ok: false is a failed hold")
        check(handed.doneLine(handedBack: true) == "Finish in Calendar"
                && ProactiveOutcome.parse(Data(#"{"ok":true,"open_url":"https://mail.google.com/"}"#.utf8)).doneLine(handedBack: true) == "Opened to finish"
                && ProactiveOutcome.parse(Data(#"{"ok":true}"#.utf8)).doneLine(handedBack: false) == "Done",
              "otherwise the service's sentence, else Opened to finish or Done")
        // The card draws that line as a warning, not with the success checkmark.
        check(ProactiveOutcome.doneWarns(holdFailed.doneLine(handedBack: false)),
              "a reply whose calendar hold failed is drawn as a warning")
        check(!ProactiveOutcome.doneWarns(holdAdded.doneLine(handedBack: false))
                && !ProactiveOutcome.doneWarns(handed.doneLine(handedBack: true))
                && !ProactiveOutcome.doneWarns("Opened to finish") && !ProactiveOutcome.doneWarns(""),
              "every other done line keeps its checkmark")

        // A reply's fire waits as long as the service may take (two round trips
        // to Mail, 45 seconds each); no answer in that time is not "it failed".
        check(ProactiveCard.Action(method: "email_reply").fireTimeout == 120
              && ProactiveCard.Action(method: "text_reply").fireTimeout == 120
              && ProactiveCard.Action(method: "reminder").fireTimeout == 60, "a reply's fire gets the composer's 120 seconds")
        check(!ProactiveOutcome.neverReached(URLError(.timedOut)) && !ProactiveOutcome.neverReached(URLError(.networkConnectionLost))
              && !ProactiveOutcome.neverReached(CocoaError(.fileNoSuchFile)),
              "a timeout or a dropped connection doesn't prove a reply wasn't sent")
        check(ProactiveOutcome.neverReached(URLError(.cannotConnectToHost)) && ProactiveOutcome.neverReached(URLError(.badURL)),
              "a request that never reached the service sent nothing")

        // One sentence on top, the work behind it, and the three rows' lines.
        let top = decode(#"{"lede":"Hack Day fills your midday. More later.","summary":"Ignored.","stats":{"read":49,"found":3,"drafted":1,"as_of":5}}"#)
        check(top?.headline == "Hack Day fills your midday." && top?.stats == .init(read: 49, found: 3, drafted: 1, asOf: 5),
              "the lede wins and is cut to one sentence: \(top?.headline ?? "")")
        check(top?.workLine == "Harbor read 49 emails and texts · found 3 things · drafted 1 reply", "work line: \(top?.workLine ?? "")")
        check(top?.workLine(short: true) == "Harbor read 49 emails and texts · drafted 1 reply",
              "the short work line leaves out what was found: \(top?.workLine(short: true) ?? "")")
        check(ProactiveState(summary: "Dr. Lee moved it to 4:15. Mom called.").headline == "Dr. Lee moved it to 4:15.",
              "titles and clocks don't end a sentence")
        check(ProactiveState(summary: "Call Mom. Then rest.").headline == "Call Mom.", "a short word still ends one")
        check(ProactiveState().headline == nil && ProactiveState().workLine == nil, "no lede, summary or stats: nothing")
        check(top?.footLine == "Harbor read 49 · found 3", "the footer's short read line: \(top?.footLine ?? "")")
        check(decode(#"{"stats":{"read":12,"found":2,"drafted":0,"filtered":5}}"#)?.footLine == "Harbor read 12 · skipped 5 · found 2",
              "skipped newsletters in the footer")
        check(ProactiveState().footLine == nil && decode(#"{"stats":{"read":0}}"#)?.footLine == nil, "nothing read: no footer line")
        check(decode(#"{"stats":{"read":1,"found":1,"drafted":0}}"#)?.workLine == "Harbor read 1 email and texts · found 1 thing",
              "singular, and no drafted part at zero")
        check(decode(#"{"stats":{"read":0}}"#)?.workLine == nil && decode(#"{"stats":"x"}"#)?.stats == nil, "nothing read hides the line")
        // What the cycle cut at its caps and the rows it skipped as bulk: optional, read leniently.
        let skipped = decode(#"{"stats":{"read":12,"found":2,"drafted":0,"filtered":7,"cut":{"mail":3,"texts":"x","notes":-1,"threads":2},"filtered_rows":[{"id":"m1","source":"mail","sender":"Shop <s@x.com>","title":"50% off","ts":5},{"id":2,"sender":"Club"},{"title":""},7]}}"#)
        check(skipped?.stats?.filtered == 7 && skipped?.stats?.cut == ["mail": 3, "threads": 2]
              && skipped?.stats?.cutCount("mail", "texts", "threads") == 5 && skipped?.stats?.cutCount("reminders", "notes") == 0
              && skipped?.stats?.filteredRows == [.init(id: "m1", source: "mail", sender: "Shop <s@x.com>", title: "50% off", ts: 5),
                                                  .init(id: "2", sender: "Club")],
              "cut counts and skipped rows decode leniently: \(String(describing: skipped?.stats))")
        check(top?.stats?.cut == [:] && top?.stats?.filteredRows == nil
              && decode(#"{"stats":{"read":1,"cut":7,"filtered_rows":"x"}}"#)?.stats?.filteredRows == nil
              && decode(#"{"stats":{"read":1,"cut":7}}"#)?.stats?.cut == [:],
              "an older service, or a wrong shape, leaves the Brief as it was")
        let rows = ProactiveState(todos: [
            .init(id: "1", title: "Readings", source: "reminders"), .init(id: "2", title: "readings!", source: "reminders"),
            .init(id: "3", title: "Worksheet 3", source: "reminders"), .init(id: "4", title: "Done", source: "mail", done: true),
        ], threads: [
            .init(id: "a", source: "mail", who: "Priya", receivedTs: 9),
            .init(id: "b", source: "mail", who: "Ed", needsReply: true, receivedTs: 10),
            .init(id: "c", source: "messages", who: "Mom", needsReply: true, receivedTs: 8),
            .init(id: "d", source: "mail", who: "Corin", needsReply: true, receivedTs: 1),
            .init(id: "e", source: "mail", who: "Ed", receivedTs: 2), .init(id: "f", source: "mail", who: "Lee", receivedTs: 3),
            .init(id: "g", source: "mail", who: "Team", receivedTs: 4),
        ])
        check(rows.todoLine == "3 to-dos · Readings ×2, Worksheet 3", "to-do row: \(rows.todoLine)")
        check(rows.peopleLine == "Mail and texts · Ed, Mom, Corin, +3", "people row: \(rows.peopleLine)")
        check(ProactiveState().todoLine == "No to-dos" && ProactiveState().peopleLine == "Mail and texts · nothing new", "empty rows")
        let block = decode(#"{"cards":[{"id":"b","title":"Worksheet 3","action":{"method":"block_time","slot":{"start":100,"end":200}}},{"id":"x","action":{"method":"block_time","slot":{"start":5,"end":1}}}]}"#)
        check(block?.cards.first?.action?.slot == .init(start: 100, end: 200) && block?.cards.first?.action?.label == "Block the time?"
              && block?.cards.last?.action?.slot == nil, "a block-time card holds its slot; a backwards slot is dropped")
        check(block?.cards.first?.chipTitle == "Worksheet 3", "chips name the card")

        let ranked = ProactiveState(threads: [
            .init(id: "org", source: "mail", who: "Hackathon Team", receivedTs: 50),
            .init(id: "fyi", source: "mail", who: "Priya", receivedTs: 10),
            .init(id: "reply-org", source: "mail", who: "NSU Admissions", needsReply: true, receivedTs: 40),
            .init(id: "reply", source: "messages", who: "Mom", needsReply: true, receivedTs: 5),
        ])
        check(ranked.orderedThreads.map(\.id) == ["reply", "reply-org", "fyi", "org"],
              "replies first, then people over organizations, then newest: \(ranked.orderedThreads.map(\.id))")
        check(ProactiveThread(id: "x", source: "mail", who: "no-reply@canvas").isOrganization
              && !ProactiveThread(id: "y", source: "mail", who: "Ed").isOrganization, "organizations by name")

        // Each to-do and thread's trailing ×: Clear for every row the service
        // fingerprinted, Mark done only for an open dated reminder.
        let actionable = decode("""
        {"state":"ready","todos":[
          {"id":"todo:r","title":"Harbor verification timed 2113","source":"reminders","due_ts":1700000000,
           "due_label":"Overdue · 2 days","kind":"reminder","done":false,"fingerprint":"aaaaaaaaaaaaaaaaaaaaaaaa","can_complete":true},
          {"id":"todo:m","title":"Reply to Dana","source":"mail","fingerprint":"bbbbbbbbbbbbbbbbbbbbbbbb"},
          {"id":"todo:d","title":"Done one","source":"reminders","done":true,"fingerprint":"cccccccccccccccccccccccc",
           "can_complete":true},
          {"id":"todo:old","title":"Older service","source":"reminders","can_complete":true}],
         "threads":[{"id":"thread:t","source":"messages","who":"Mom","title":"Dinner Sunday?",
                     "fingerprint":"dddddddddddddddddddddddd"},
                    {"id":"thread:o","source":"mail","who":"Ed","title":"Old"}]}
        """)
        check(actionable?.todos.map(\.actionRow.actions) == [[.clear, .markDone], [.clear], [.clear], []],
              "to-do actions: \(actionable?.todos.map(\.actionRow.actions) ?? [])")
        check(actionable?.todos.first?.actionRow.route == NeedsYouRow.todoRoute
              && actionable?.todos.first?.actionRow.fingerprint == "aaaaaaaaaaaaaaaaaaaaaaaa", "a to-do's route and fingerprint")
        check(actionable?.threads.map(\.actionRow.actions) == [[.clear], []], "a thread offers Clear only")
        check(actionable?.threads.first?.actionRow.route == NeedsYouRow.threadRoute
              && actionable?.threads.first?.actionRow.text == "Mom: Dinner Sunday?", "a thread's route and label text")
        check(actionable?.threads.first?.actionRow.help(.clear).contains("Nothing is marked read") == true
              && actionable?.todos.first?.actionRow.help(.clear).contains("stays in Reminders") == true,
              "each Clear says what it leaves alone")

        // A reply never sends a draft the person hasn't seen: the first tap opens
        // it, and Send (inside the shown draft) sends it.
        let reply = ProactiveCard.Action(method: "text_reply", button: "Text Maya back?", draft: "Sounds good!")
        check(reply.primaryStep(draftOpen: false) == .openDraft && reply.primaryLabel(draftOpen: false) == "Text Maya back?",
              "a closed reply's button opens the draft")
        check(reply.primaryStep(draftOpen: true) == .fire && reply.primaryLabel(draftOpen: true) == "Send",
              "an open reply's button is Send")
        let reminder = ProactiveCard.Action(method: "reminder", button: "Set the reminder?")
        check(reminder.primaryStep(draftOpen: false) == .fire && reminder.primaryLabel(draftOpen: false) == "Set the reminder?",
              "a card with nothing to send fires on its first tap")

        // Unread sources: no all-clear for what Harbor couldn't read.
        let coverage = [SourceAccess(source: "calendar", ready: false, blocked: "calendar_access"),
                        SourceAccess(source: "reminders", ready: true),
                        SourceAccess(source: "email", ready: false, state: "unavailable", blocked: "mail_closed"),
                        SourceAccess(source: "messages", ready: false, blocked: "full_disk_access")]
        let ownOnly = ProactiveState(state: "ready")
        check(ownOnly.unreadSources(coverage).map { $0.source } == ["calendar", "email", "messages"], "unread in reading order")
        // A linked account alone isn't a read: it may be expired or failing.
        var linked = ProactiveState(state: "ready", accounts: ["me", "ada@gmail.com"])
        linked.ownerID = "me"
        check(linked.unreadSources(coverage).map { $0.source } == ["calendar", "email", "messages"],
              "a linked Google account that hasn't read recently doesn't count")
        linked.mailReadBy = ["ada@gmail.com"]
        check(linked.unreadSources(coverage).map { $0.source } == ["calendar", "messages"],
              "mail a connected Google account read recently counts as read")
        let decoded = decode(#"{"state":"ready","accounts":["me","ada@gmail.com"],"mail_read_by":["ada@gmail.com"],"mail_unread_by":["work@gmail.com"]}"#)
        check(decoded?.mailReadBy == ["ada@gmail.com"] && decoded?.mailUnreadBy == ["work@gmail.com"], "mail_read_by and mail_unread_by decode")
        // One account read, one unchecked: mail is only partly read, even when Mail.app is ready.
        linked.mailUnreadBy = ["work@gmail.com"]
        let partly = linked.unreadSources(coverage.map { $0.source == "email" ? SourceAccess(source: "email", ready: true) : $0 })
        check(partly.map { $0.source } == ["calendar", "email", "messages"]
              && partly.first { $0.source == "email" }?.headline == "Harbor hasn't finished checking work@gmail.com yet",
              "an unchecked Google account keeps mail unread, by name")
        linked.mailUnreadReasons = ["work@gmail.com": "reconnect"]
        check(linked.unreadSources(coverage).first { $0.source == "email" }?.headline == "Couldn't check work@gmail.com",
              "reconnect only when the service says so")
        check(decode(#"{"state":"ready","mail_unread_by":["w@x.com"],"mail_unread_reasons":{"w@x.com":"reconnect"}}"#)?
                .uncheckedMail == UncheckedMail(reconnect: ["w@x.com"]), "mail_unread_reasons decodes")
        check(ProactiveState.attentionEmptyLine(unread: partly) == nil, "no inbox all-clear while an account is unchecked")
        check(ProactiveState.attentionEmptyLine(unread: ownOnly.unreadSources(coverage)) == nil,
              "no \"Nothing in your inbox or texts\" while either is unread")
        check(ProactiveState.attentionEmptyLine(unread: []) == "Nothing in your inbox or texts needs you.", "the all-clear when both were read")
        check(ownOnly.todoLine(unread: ownOnly.unreadSources(coverage)) == "No to-dos in what Harbor could read"
              && ownOnly.todoLine(unread: []) == "No to-dos", "the to-do row is honest about what was read")
        check(ProactiveState.emptyDayLine(calendarUnread: true) == "Harbor can't see your calendar yet"
              && ProactiveState.emptyDayLine(calendarUnread: false) == "Nothing on your calendar today"
              && ProactiveState.emptyDayLine(calendarUnread: false, earlierToday: 1) == "Nothing left on your calendar today",
              "the calendar row: never \"else\" with nothing listed above it")
        // B1: who a row is from, as shown; the service's text is kept for Clear.
        let groupTodo = ProactiveTodo(id: "g", title: "Pick a time", source: "messages", who: "Lee in of 3 (Dana, Lee, Sam)")
        check(groupTodo.shownWho == "Lee in a group of 3 (Dana, Lee, Sam)" && groupTodo.who == "Lee in of 3 (Dana, Lee, Sam)"
              && groupTodo.dayInput.who == groupTodo.shownWho, "a group text's to-do names the group, in the Brief and on Day")
        let groupThread = ProactiveThread(id: "t", source: "messages", who: "Lee in ")
        check(groupThread.shownWho == "Lee" && groupThread.actionRow.text.hasPrefix("Lee in"), "a thread's sender without a bare \"in\"")
        let nothingRead = decode(#"{"state":"ready","stats":{"read":0},"accounts":[],"reason":"Harbor hasn't read your mail and texts yet. Tap Analyze now.","unread":["calendar","email"]}"#)
        check(nothingRead?.hasReadNothing == true && nothingRead?.reason.hasPrefix("Harbor hasn't read") == true
              && nothingRead?.unread == ["calendar", "email"], "ready with nothing read is not an all-clear; reason and unread decode")
        check(decode(#"{"state":"ready","stats":{"read":4}}"#)?.hasReadNothing == false, "a cycle that read something")

        // R6: a reply that has a card is not also a mail row.
        let replyCard = ProactiveCard(id: "c-ed", title: "Reply to Ed", sources: [ProactiveCard.Source(kind: "mail", ref: "ed-1")],
                                      action: ProactiveCard.Action(method: "email_reply", button: "Send", draft: "Hi"))
        let edThread = ProactiveThread(id: "thread:ed-1", source: "mail", who: "Ed", needsReply: true)
        let momThread = ProactiveThread(id: "thread:mom-1", source: "messages", who: "Mom", needsReply: true)
        check(ProactiveState.threads([edThread, momThread], coveredBy: [replyCard]).map(\.id) == ["thread:mom-1"],
              "a reply card's thread (by its source ref) leaves the mail rows; the others stay")
        var byMessage = ProactiveCard(id: "c-ed2", title: "Reply to Ed",
                                      action: ProactiveCard.Action(method: "email_reply", button: "Send", draft: "Hi"))
        byMessage.replyRef = ["message_id": "<ed@x>"]
        let edMail = ProactiveThread(id: "t-ed", source: "mail", who: "Ed", needsReply: true, replyRef: ["message_id": "<ed@x>"])
        check(ProactiveState.threads([edMail, momThread], coveredBy: [byMessage]).map(\.id) == ["thread:mom-1"],
              "a reply card's thread (by its message id) leaves the mail rows")
        let reminderCard = ProactiveCard(id: "c-exam", title: "Remind me", sources: [ProactiveCard.Source(kind: "mail", ref: "ed-1")],
                                         action: ProactiveCard.Action(method: "reminder", button: "Set"))
        check(ProactiveState.threads([edThread], coveredBy: [reminderCard]).map(\.id) == ["thread:ed-1"],
              "a card that isn't a reply keeps its thread")
        check(ProactiveState.threads([edMail], coveredBy: []).map(\.id) == ["t-ed"], "no cards, every thread")

        // R6: school work and to-dos as one list, most urgent first.
        let day0: Double = 1_700_000_000, noon = day0 + 12 * 3600
        let plate = ProactiveState.plate(
            todos: [ProactiveTodo(id: "later", title: "Later", source: "reminders", dueTs: day0 + 3 * 86400, dueLabel: "Tue"),
                    ProactiveTodo(id: "late", title: "Late", source: "reminders", dueTs: day0 - 86400, dueLabel: "Overdue · 1 day"),
                    ProactiveTodo(id: "none", title: "Undated", source: "mail"),
                    ProactiveTodo(id: "tom", title: "Tomorrow", source: "reminders", dueTs: day0 + 86400 + 3600, dueLabel: "Tomorrow")],
            school: [StudyDaySummary.Due(id: "lab", title: "Lab 5", dueTS: day0 + 23 * 3600),
                     StudyDaySummary.Due(id: "quiz", title: "Quiz", dueTS: day0 + 86400 + 600)],
            isDone: { _ in false }, now: noon, dayStart: day0, todayEnd: day0 + 86400, tomorrowEnd: day0 + 2 * 86400)
        check(plate.map(\.id) == ["todo:late", "school:lab", "school:quiz", "todo:tom", "todo:later", "todo:none"],
              "overdue, today, tomorrow (by time), later, undated: \(plate.map(\.id))")
        check(plate.filter(\.isSchool).count == 2, "school rows keep their kind")
        // R6 polish: an event the calendar line already names is not also a to-do row.
        let events = [ProactiveTodo(id: "hack", title: "Hack Day", source: "calendar", dueTs: noon, dueLabel: "12 PM", kind: "event"),
                      ProactiveTodo(id: "fair", title: "Career fair", source: "calendar", dueTs: day0 + 86400 + 3600, kind: "event"),
                      ProactiveTodo(id: "prep", title: "Hack Day", source: "reminders", dueTs: noon, kind: "task")]
        let named = ProactiveState.plate(todos: events, school: [], isDone: { _ in false }, now: day0, dayStart: day0,
                                         todayEnd: day0 + 86400, tomorrowEnd: day0 + 2 * 86400, named: ["hack day!"])
        check(named.map(\.id) == ["todo:prep", "todo:fair"],
              "the named event leaves the list; tomorrow's event and a to-do sharing its name stay: \(named.map(\.id))")
        check(ProactiveState.plate(todos: events, school: [], isDone: { _ in false }, now: day0, dayStart: day0,
                                   todayEnd: day0 + 86400, tomorrowEnd: day0 + 2 * 86400).count == 3,
              "with nothing named, every event stays")

        // Day's own task-like items in the Brief's to-do list: a planner task and a Needs you reminder.
        let fitTask = DayTimeline.BriefTask(id: "task:u1", title: "Call Sam back", dueLabel: "", note: "No gap long enough",
                                            due: nil, taskID: "u1")
        let dueTask = DayTimeline.BriefTask(id: "need:reminders:a2", title: "Pay the library fine", dueLabel: "Due 5 PM",
                                            note: "", due: noon + 3600, needID: "reminders:a2")
        let dayTask = ProactiveTodo(day: fitTask)
        let dayDue = ProactiveTodo(day: dueTask, fingerprint: "bbbbbbbbbbbbbbbbbbbbbbbb", canComplete: true)
        check(dayTask.planTaskID == "u1" && dayTask.needID == nil && dayTask.who == "No gap long enough" && !dayTask.canAddToDay,
              "a planner task keeps its id for the check-off and why it didn't fit")
        check(dayTask.actionRow.actions.isEmpty, "a planner task has no Clear or Mark done of its own (no engine id)")
        check(dayDue.needID == "reminders:a2" && dayDue.dueLabel == "Due 5 PM" && dayDue.dueTs == noon + 3600 && dayDue.source == "reminders",
              "a due reminder keeps its due line")
        check(dayDue.actionRow.route == NeedsYouRow.needsYouRoute && dayDue.actionRow.id == "reminders:a2"
              && dayDue.actionRow.actions == [.clear, .markDone],
              "Mark done answers on the Needs you route under the reminder's own id: \(dayDue.actionRow.actions)")
        check(ProactiveTodo(id: "engine", title: "x", source: "reminders").actionRow.route == NeedsYouRow.todoRoute,
              "an engine to-do still answers on the to-do route")
        let mixed = ProactiveState.plate(todos: [ProactiveTodo(id: "e1", title: "Reply to Dana", source: "mail", dueLabel: "This week"),
                                                 dayDue, dayTask],
                                         school: [], isDone: { _ in false }, now: noon, dayStart: day0,
                                         todayEnd: day0 + 86400, tomorrowEnd: day0 + 2 * 86400)
        check(Set(mixed.map(\.id)) == ["todo:e1", "todo:need:reminders:a2", "todo:task:u1"] && mixed.count == 3,
              "Day's items sit in the one list with the engine's: \(mixed.map(\.id))")

        // Back after a long gap: the Brief says it is still building (service/proactive/brief_warmup.py).
        let buildingJSON = #"{"state":"ready","as_of":1700000000,"building":true,"building_for":["email","calendar","day","drafts",""],"late":[]}"#
        let building = try! JSONDecoder().decode(ProactiveState.self, from: Data(buildingJSON.utf8))
        check(building.building && building.buildingFor == ["email", "calendar", "day", "drafts"] && building.late.isEmpty,
              "building and its sources decode (blank ids dropped): \(building.buildingFor)")
        let plain = try! JSONDecoder().decode(ProactiveState.self, from: Data(#"{"state":"ready","as_of":1700000000}"#.utf8))
        check(!plain.building && plain.buildingFor.isEmpty && plain.late.isEmpty, "an older service: not building")
        check(BriefBuilding.label == "Building your Brief…", "the building row's words")
        check(!BriefBuilding.label.lowercased().contains("analy") && !BriefBuilding.emptyLine.lowercased().contains("analy"),
              "the building lines never word the same cycle as a second, \"analyze\" thing")
        check(BriefBuilding.names(["email", "calendar", "day", "drafts"]) == ["Mail", "Calendar", "Drafts"],
              "Day is left out beside Calendar, which it plans from")
        check(BriefBuilding.names(["day", "bogus"]) == ["Day"], "Day alone is named; unknown ids are dropped")
        check(BriefBuilding.waitingLine(["email", "messages"]) == "Waiting for Mail and Messages", "the waiting tooltip")
        check(BriefBuilding.waitingLine([]) == nil, "nothing waited for: no tooltip")
        check(BriefBuilding.lateLine(["messages"]) == "Showing what's here · Messages hasn't come in yet",
              "after the timeout, the one late source is named")
        check(BriefBuilding.lateLine(["email", "reminders", "day", "drafts"])
              == "Showing what's here · Mail, Reminders and Drafts haven't come in yet",
              "several late sources: \(BriefBuilding.lateLine(["email", "reminders", "day", "drafts"]) ?? "")")
        check(BriefBuilding.lateLine([]) == nil, "nothing late: no line")
        check(!BriefBuilding.emptyLine.lowercased().contains("nothing") && BriefBuilding.emptyLine.contains("building"),
              "the empty line while building is never an all-clear")
        check(BriefPlate.calendarLine(upcoming: [], allDay: [], earlierToday: 0, calendarUnread: false, calendarBuilding: true)
              == "Calendar is still coming in", "no \"nothing on your calendar\" while Calendar is coming in")
        check(BriefPlate.calendarLine(upcoming: ["9 AM Lab"], allDay: [], earlierToday: 0, calendarUnread: false, calendarBuilding: true)
              == "9 AM Lab", "what is known still shows while building")
        check(BriefPlate.calendarLine(upcoming: [], allDay: [], earlierToday: 0, calendarUnread: false)
              == "Nothing on your calendar today", "once Calendar is in, the plain line")
        check(BriefBuilding.calendarPending(building: false, buildingFor: [], late: ["calendar", "drafts"]),
              "after the timeout a late Calendar is still pending: no empty-calendar line beside the late line")
        check(BriefBuilding.calendarPending(building: true, buildingFor: ["email"], late: ["calendar"]),
              "a silent Calendar while building is pending")
        check(BriefBuilding.calendarPending(building: true, buildingFor: ["calendar"], late: []),
              "a Calendar still waited for is pending")
        check(!BriefBuilding.calendarPending(building: false, buildingFor: ["calendar"], late: ["email"]),
              "Calendar in, only Mail late: the plain calendar line")

        let askedAt = BriefReplied.key(id: "thread:a", receivedTs: 1_800_000_000)
        check(BriefReplied.listed(id: "thread:a", receivedTs: 1_800_000_000, replied: [], replying: nil),
              "an unanswered thread is listed")
        check(BriefReplied.listed(id: "thread:a", receivedTs: 1_800_000_000, replied: [askedAt], replying: "thread:a"),
              "a thread answered from the Brief stays while its reply shows Sent")
        check(!BriefReplied.listed(id: "thread:a", receivedTs: 1_800_000_000, replied: [askedAt], replying: nil),
              "then it leaves the list once the reply is closed")
        check(BriefReplied.listed(id: "thread:b", receivedTs: 1_800_000_000, replied: [askedAt], replying: nil),
              "other threads stay")
        check(BriefReplied.listed(id: "thread:a", receivedTs: 1_800_000_600, replied: [askedAt], replying: nil),
              "a new message in the same text conversation shows again after a reply")
        let laterAt = BriefReplied.key(id: "thread:a", receivedTs: 1_800_000_600)
        check(BriefReplied.kept([askedAt], listed: ["thread:a"], answered: [laterAt]).isEmpty,
              "the reply to the older message is forgotten once a newer one is listed")
        check(BriefReplied.kept([askedAt], listed: ["thread:a"], answered: [askedAt]) == [askedAt],
              "the reply is kept while the message it answered is still the listed one")
        check(BriefReplied.kept([askedAt], listed: ["thread:a"], answered: nil) == [askedAt]
                && BriefReplied.kept([askedAt], listed: ["thread:b"], answered: nil).isEmpty,
              "without keys, a reply is kept exactly while its thread is listed")
        let standup: [BriefEvents.Row] = [(start: 1_800_003_600, end: 1_800_005_400, title: "Team standup")]
        check(BriefEvents.same(standup, [(start: 1_800_003_600, end: 1_800_005_400, title: "Team standup")]),
              "the same events read the same")
        check(!BriefEvents.same(standup, [(start: 1_800_003_600, end: 1_800_007_200, title: "Team standup")]),
              "a moved end time redraws the Brief's section")
        check(!BriefEvents.same(standup, [(start: 1_800_003_600, end: nil, title: "Team standup")]),
              "an end time dropped redraws it too")
        check(!BriefEvents.same(standup, []), "an event gone redraws it")
        let todayKey = BriefHold.key(day: "2027-01-15", zone: "America/Los_Angeles")
        check(BriefHold.pick(current: "fresh", held: (todayKey, "held"), key: todayKey, failed: false) == "fresh",
              "the current plan always wins")
        check(BriefHold.pick(current: nil as String?, held: (todayKey, "held"), key: todayKey, failed: false) == "held",
              "while today's read is on its way, the plan held for today shows at once")
        check(BriefHold.pick(current: nil as String?, held: (todayKey, "held"),
                             key: BriefHold.key(day: "2027-01-16", zone: "America/Los_Angeles"), failed: false) == nil,
              "never a plan held for another day")
        check(BriefHold.pick(current: nil as String?, held: (todayKey, "held"),
                             key: BriefHold.key(day: "2027-01-15", zone: "Europe/Paris"), failed: false) == nil,
              "never a plan held for another time zone")
        check(BriefHold.pick(current: nil as String?, held: (todayKey, "held"), key: todayKey, failed: true) == nil,
              "never after a failed read")
        // Emails and texts leave Day's Still to fit and become pages of the Brief's large card.
        let pageMail = ProactiveTodo(id: "m1", title: "Reply about the lab", source: "mail", who: "Dana Okafor",
                                     quote: "can you send it by Friday?", dueTs: 100, dueLabel: "Fri")
        let pageText = ProactiveTodo(id: "m2", title: "Pick a time", source: "messages", who: "Jo")
        let pageCarded = ProactiveTodo(id: "m3", title: "Thanks for the extension", source: "mail", cardID: "card-1")
        let pageReminder = ProactiveTodo(id: "r1", title: "Readings", source: "reminders")
        let pageAgain = ProactiveTodo(id: "m4", title: "Reply about the lab!", source: "mail")
        let pagesFound = BriefReady.messageTodos([pageMail, pageText, pageCarded, pageReminder, pageAgain], cardIDs: ["card-1"], isOpen: { _ in true })
        check(pagesFound.map { $0.id } == ["m1", "m2"],
              "only emails and texts become pages, once each, and none a card already shows")
        check(BriefReady.messageTodos([pageMail], cardIDs: [], isOpen: { _ in false }).isEmpty, "a done or cleared one is no page")
        // Two emails with one title (a timesheet asked for two weeks running) are two pages, so the
        // later deadline is never hidden behind the first; one email is still one page.
        var timesheetOne = ProactiveTodo(id: "m5", title: "Submit your timesheet", source: "mail", dueTs: 100, dueLabel: "Mon")
        timesheetOne.ref = "mail-week-1"
        var timesheetTwo = ProactiveTodo(id: "m6", title: "Submit your timesheet", source: "mail", dueTs: 200, dueLabel: "Fri")
        timesheetTwo.ref = "mail-week-2"
        var timesheetAgain = ProactiveTodo(id: "m7", title: "Submit your timesheet!", source: "mail")
        timesheetAgain.ref = "mail-week-1"
        check(BriefReady.messageTodos([timesheetOne, timesheetTwo, timesheetAgain], cardIDs: [], isOpen: { _ in true })
                .map { $0.id } == ["m5", "m6"], "two emails with one title are two pages; the same email is one")
        let timesheetNoRef = ProactiveTodo(id: "m8", title: "Submit your timesheet", source: "mail")
        check(BriefReady.messageTodos([timesheetNoRef, timesheetOne, timesheetTwo], cardIDs: [], isOpen: { _ in true })
                .map { $0.id } == ["m8"], "a to-do with no ref still stands for every one of its title")
        check(BriefReady.messageTodos([timesheetOne, timesheetNoRef, timesheetTwo], cardIDs: [], isOpen: { _ in true })
                .map { $0.id } == ["m5", "m6"], "one with no ref after one with a ref is still the same one")
        check(BriefReady.todoTag(pageMail, now: 200) == "OVERDUE" && BriefReady.todoTag(pageMail, now: 50) == "DUE"
                && BriefReady.todoTag(pageText, now: 50) == "TO DO", "a page's tag says whether it is due")
        check(BriefReady.todoMeta(pageMail) == "MAIL · FRI" && BriefReady.todoFrom(pageMail) == "From Dana Okafor"
                && BriefReady.todoFrom(pageCarded) == nil, "a page says where it came from, when and who sent it")
        check(BriefReady.todoDid(pageMail, addedToDay: false) == "Harbor made a to-do from this email"
                && BriefReady.todoDid(pageText, addedToDay: false) == "Harbor made a to-do from this text"
                && BriefReady.todoDid(pageMail, addedToDay: true) == "Added to your Day", "a page says what Harbor already did")
        check(BriefReady.todoPageID("m1") != "m1", "a to-do's page id never matches a card's")

        // A check-off or Add to Day made here holds for the ask it was made on: a to-do is
        // named by its conversation, and someone writing again is a new ask, still open.
        let askTodos = decode("""
        {"state":"ready","todos":[{"id":"todo:k","title":"Talk tomorrow","source":"messages","who":"Kim","ask":"ask:messages:k@100"},
         {"id":"todo:r","title":"Water the plants","source":"reminders"}]}
        """)?.todos ?? []
        check(askTodos.map(\.ask) == ["ask:messages:k@100", ""], "a to-do's ask decodes; a rule-made one has none")
        var askFirst = ProactiveTodo(id: "todo:k", title: "Talk tomorrow", source: "messages", who: "Kim")
        askFirst.ask = "ask:messages:k@100"
        var askReworded = askFirst
        askReworded.title = "Talk with Kim tomorrow"
        var askAgain = askFirst
        askAgain.title = "Bring the charger on Saturday"
        askAgain.ask = "ask:messages:k@900"
        var askNone = askAgain
        askNone.ask = ""
        let ticked = BriefTodoMark(true, for: askFirst)
        check(BriefTodoMark.state(ticked, of: askFirst, plan: false), "a check-off shows at once, ahead of the plan")
        check(BriefTodoMark.state(ticked, of: askReworded, plan: false), "the same ask, worded again, stays checked")
        check(!BriefTodoMark.state(ticked, of: askAgain, plan: false), "a new ask in the same conversation shows open")
        check(BriefTodoMark.state(ticked, of: askAgain, plan: true), "for a new ask the plan's own word stands")
        check(!BriefTodoMark.state(BriefTodoMark(false, for: askFirst), of: askFirst, plan: true), "an uncheck shows at once too")
        check(!BriefTodoMark.state(nil, of: askFirst, plan: false) && BriefTodoMark.state(nil, of: askFirst, plan: true),
              "with no mark, the plan's word")
        check(BriefTodoMark.state(BriefTodoMark(true, for: nil), of: askAgain, plan: false), "a mark made by id alone (a planner task) holds by id")
        check(BriefTodoMark.state(ticked, of: askNone, plan: false), "a to-do with no ask (rule-made, an older service) holds by id")
        let addedMarks: [String: BriefTodoMark] = ["todo:k": BriefTodoMark(true, for: askFirst),
                                                   "todo:unlisted": BriefTodoMark(true, for: askAgain),
                                                   "todo:off": BriefTodoMark(false, for: nil)]
        check(BriefTodoMark.held(addedMarks, listed: [askFirst]) == ["todo:k", "todo:unlisted"], "added to Day shows at once")
        check(BriefTodoMark.held(addedMarks, listed: [askReworded]) == ["todo:k", "todo:unlisted"], "the same ask stays added")
        check(BriefTodoMark.held(addedMarks, listed: [askAgain]) == ["todo:unlisted"], "a new ask in the same conversation isn't added yet")
        check(BriefTodoMark.held(addedMarks, listed: []) == ["todo:k", "todo:unlisted"], "with no plan to compare, every mark stands")
        // The service's own record of Add to Day (added_to_day, for the ask it was made
        // on) outlives a relaunch: with no local mark, it is the plan's word.
        let addedTodos = decode("""
        {"state":"ready","todos":[{"id":"todo:k","title":"Talk tomorrow","source":"messages","ask":"ask:messages:k@100","added_to_day":true},
         {"id":"todo:r","title":"Water the plants","source":"reminders"}]}
        """)?.todos ?? []
        check(addedTodos.map(\.addedToDay) == [true, false], "added to Day decodes; a to-do without it isn't added")
        check(addedTodos.first.map { BriefTodoMark.state(nil, of: $0, plan: $0.addedToDay) } == true,
              "after a relaunch, with no local mark, a to-do the service added shows added")

        // The service drops a fired card at once, so the next read of the plan can come
        // before its question is answered or its warning read: the Brief keeps the card,
        // in its place, until it lets it go (BriefKeptCard).
        let cardBefore = ProactiveCard(id: "c-a", title: "Reply to Dana")
        let cardFired = ProactiveCard(id: "c-b", title: "Set the reminder?")
        let cardAfter = ProactiveCard(id: "c-c", title: "Book the room", account: "work@example.com")
        let keptFired = BriefKeptCard(card: cardFired, listed: ["c-a", "c-b", "c-c"])
        let everyCard: (ProactiveCard) -> Bool = { _ in true }
        check(keptFired.before == ["c-a"], "a kept card remembers what was listed before it")
        check(BriefKeptCard.merged([cardBefore, cardAfter], kept: [keptFired], belongs: everyCard).map(\.id) == ["c-a", "c-b", "c-c"],
              "after the plan drops a fired card, it is still shown, in its place")
        check(BriefKeptCard.merged([cardBefore, cardFired, cardAfter], kept: [keptFired], belongs: everyCard).map(\.id)
                == ["c-a", "c-b", "c-c"], "a kept card the plan still lists is shown once")
        check(BriefKeptCard.merged([cardAfter], kept: [BriefKeptCard(card: cardBefore, listed: ["c-a", "c-c"])],
                                   belongs: everyCard).map(\.id) == ["c-a", "c-c"], "a kept card that was first stays first")
        check(BriefKeptCard.merged([cardBefore], kept: [BriefKeptCard(card: cardAfter, listed: ["c-a", "c-b", "c-c"]), keptFired],
                                   belongs: everyCard).map(\.id) == ["c-a", "c-b", "c-c"], "two kept cards keep their order")
        let workChip = ProactiveState(accounts: ["me", "work@example.com"])
        check(BriefKeptCard.merged([cardAfter], kept: [keptFired],
                                   belongs: { workChip.belongs($0.account, to: "work@example.com") }).map(\.id) == ["c-c"],
              "a kept card from another account than the chosen chip isn't shown")
        check(BriefKeptCard.merged([cardBefore, cardAfter], kept: [], belongs: everyCard).map(\.id) == ["c-a", "c-c"],
              "once let go, a fired card the plan dropped is gone")

        // READY FOR YOU's Emails tab.
        let tabMail = ProactiveThread(id: "e1", source: "mail", who: "Dana Okafor", title: "Lab report",
                                      summary: "Asks for the lab report by Friday.", needsReply: true)
        let tabRead = ProactiveThread(id: "e2", source: "email", who: "Club Team", title: "",
                                      summary: "Meeting moved to 6.")
        let tabText = ProactiveThread(id: "e3", source: "messages", who: "Jo", summary: "Call me back")
        check(BriefReady.emailThreads([tabMail, tabText, tabRead]).map { $0.id } == ["e1", "e2"],
              "the Emails tab holds emails, in order, and no texts")
        check(BriefReady.tab(chosen: nil, readyItems: 3, emails: 0) == nil, "no Emails tab without an open email")
        check(BriefReady.tab(chosen: nil, readyItems: 3, emails: 2) == .ready, "Ready shows first")
        check(BriefReady.tab(chosen: .emails, readyItems: 3, emails: 2) == .emails, "the chosen tab stays")
        check(BriefReady.tab(chosen: .ready, readyItems: 0, emails: 2) == .emails, "with nothing else ready, the emails show")
        check(BriefReady.emailTag(tabMail) == "REPLY" && BriefReady.emailTag(tabRead) == "TO READ", "an email's tag")
        check(BriefReady.emailMeta(tabMail, time: "9:14 AM") == "MAIL · 9:14 AM", "an email's meta line")
        check(BriefReady.emailTitle(tabMail) == "Lab report" && BriefReady.emailSummary(tabMail) == "Asks for the lab report by Friday.",
              "subject as heading, summary under it")
        check(BriefReady.emailTitle(tabRead) == "Meeting moved to 6." && BriefReady.emailSummary(tabRead) == nil,
              "no subject: the summary is the heading, once")
        check(BriefReady.emailPageID("e1") != BriefReady.todoPageID("e1") && BriefReady.emailPageID("e1").hasPrefix(BriefReady.emailPageID("")),
              "an email's page id is its own")
        check(BriefReady.emailDid(tabMail).contains("reply") && BriefReady.emailDid(tabRead).contains("reading"),
              "an email says what Harbor did")
        // The Emails tab is the one place for email: drafted replies, threads and mail to-dos.
        let draftedMail = ProactiveCard(id: "c-reply", title: "Reply to Dana", sources: [.init(kind: "mail", ref: "mail:x1", who: "Dana Okafor")],
                                      action: .init(method: "email_reply", draft: "Hi Dana, Friday works."))
        let remindMail = ProactiveCard(id: "c-remind", title: "Remind me", sources: [.init(kind: "mail", ref: "mail:x1", who: "Dana Okafor")],
                                       action: .init(method: "reminder"))
        let draftedText = ProactiveCard(id: "c-text", title: "Reply to Jo", sources: [.init(kind: "messages", ref: "msg:j1", who: "Jo")],
                                      action: .init(method: "text_reply", draft: "ok"))
        check(BriefReady.isEmailCard(draftedMail) && !BriefReady.isEmailCard(remindMail) && !BriefReady.isEmailCard(draftedText)
                && !BriefReady.isEmailCard(ProactiveCard(id: "bare")), "a drafted reply to an email is an Emails page; texts and reminders stay on Ready")
        let todoMail = ProactiveTodo(id: "q1", title: "Send the form", source: "mail", who: "Pat Lin")
        let todoDup = ProactiveTodo(id: "q2", title: "Lab report due", source: "mail", who: "Dana Okafor")
        let todoSame = ProactiveTodo(id: "q3", title: "Sign up", source: "email", who: "club team")
        let todoTitled = ProactiveTodo(id: "q5", title: "Confirm", source: "mail", who: "Dana Okafor, registrar")
        let todoText = ProactiveTodo(id: "q4", title: "Call back", source: "messages", who: "Jo")
        let todoAll = [todoMail, todoDup, todoSame, todoText, todoTitled]
        check(BriefReady.emailTodos(todoAll, besides: [tabMail, tabRead], cards: [draftedMail]).map { $0.id } == ["q1"],
              "a mail to-do joins the tab unless its email already shows (thread or reply card)")
        // Two emails from one sender: the to-do names its own email (ref), so the other one's thread or card doesn't hide it.
        let refTodos = decode("""
        {"state":"ready","todos":[{"id":"q6","title":"Submit the lab report","source":"mail","who":"Dana Okafor","ref":"mail:x2"},
         {"id":"q7","title":"Lab report due","source":"mail","who":"Dana Okafor","ref":"mail:x1"},
         {"id":"q8","title":"Confirm","source":"mail","who":"Dana Okafor"}]}
        """)?.todos ?? []
        check(refTodos.map(\.ref) == ["mail:x2", "mail:x1", ""], "a to-do's ref decodes; an older service sends none")
        let danaThread = ProactiveThread(id: "thread:mail:x1", source: "mail", who: "Dana Okafor", needsReply: true)
        check(BriefReady.emailTodos(refTodos, besides: [danaThread], cards: []).map { $0.id } == ["q6"],
              "the same sender's thread for another email leaves this email's to-do; one without a ref goes by sender")
        check(BriefReady.emailTodos(refTodos, besides: [], cards: [draftedMail]).map { $0.id } == ["q6"],
              "the same sender's reply card for another email leaves this email's to-do")
        check(BriefReady.emailTodos(refTodos, besides: [], cards: []).map { $0.id } == ["q6", "q7", "q8"],
              "nothing shown, every mail to-do")
        check(BriefReady.otherTodos(todoAll).map { $0.id } == ["q4"], "otherTodos keeps only the non-email to-dos")
        check(BriefReady.tab(chosen: nil, readyItems: 0, emails: 1) == .emails && BriefReady.tab(chosen: .ready, readyItems: 0, emails: 1) == .emails,
              "one drafted email is enough for the tabs; with Ready empty, Emails is the default")
        // Shown because nothing else is ready, the Emails tab sits beside YOUR LISTS, so texts,
        // to-dos and school stay in reach; only an Emails tab the person chose has the Brief to itself.
        let forcedTab = BriefReady.tab(chosen: .ready, readyItems: 0, emails: 1)
        check(forcedTab == .emails && !BriefReady.emailsAlone(chosen: .ready, shown: forcedTab)
                && !BriefReady.emailsAlone(chosen: nil, shown: BriefReady.tab(chosen: nil, readyItems: 0, emails: 1)),
              "an Emails tab shown because Ready is empty keeps YOUR LISTS and the footer")
        check(BriefReady.emailsAlone(chosen: .emails, shown: BriefReady.tab(chosen: .emails, readyItems: 3, emails: 2))
                && BriefReady.emailsAlone(chosen: .emails, shown: BriefReady.tab(chosen: .emails, readyItems: 0, emails: 2)),
              "a chosen Emails tab has the Brief to itself")
        check(!BriefReady.emailsAlone(chosen: .emails, shown: BriefReady.tab(chosen: .emails, readyItems: 3, emails: 0))
                && !BriefReady.emailsAlone(chosen: .ready, shown: .ready),
              "with no email open, or Ready showing, the lists stay")

        // The Emails tab as a board: Act now, This week, Whenever.
        let boardNow: Double = 1_800_000_000
        let day: Double = 86_400
        check(BriefReady.EmailColumn.allCases.map(\.spoken) == ["Act now", "This week", "Whenever"], "three columns, in order")
        check(BriefReady.column(card: draftedMail) == .actNow, "a drafted reply is Act now")
        check(BriefReady.column(tabMail, now: boardNow) == .actNow, "an email that needs a reply is Act now")
        let freshRead = ProactiveThread(id: "e4", source: "mail", title: "Week 10 is open", receivedTs: boardNow - 3_600)
        let oldRead = ProactiveThread(id: "e5", source: "mail", title: "Newsletter", receivedTs: boardNow - 4 * day)
        check(BriefReady.column(freshRead, now: boardNow) == .thisWeek, "a fresh email to read is This week")
        check(BriefReady.column(oldRead, now: boardNow) == .whenever, "an older email to read is Whenever")
        check(BriefReady.column(tabRead, now: boardNow) == .whenever, "an email to read with no time is Whenever")
        func dueIn(_ seconds: Double?) -> ProactiveTodo {
            var todo = ProactiveTodo(id: "d", title: "Form", source: "mail")
            todo.dueTs = seconds.map { boardNow + $0 }
            return todo
        }
        check(BriefReady.column(dueIn(-day), now: boardNow) == .actNow, "overdue is Act now")
        check(BriefReady.column(dueIn(day), now: boardNow) == .actNow, "due tomorrow is Act now")
        check(BriefReady.column(dueIn(4 * day), now: boardNow) == .thisWeek, "due in four days is This week")
        check(BriefReady.column(dueIn(nil), now: boardNow) == .thisWeek, "a to-do with no date is This week")
        check(BriefReady.column(dueIn(10 * day), now: boardNow) == .whenever, "due in ten days is Whenever")
        // An email that names a deadline goes by it, as a to-do does, or by being fresh if that is sooner.
        let deadlineState = decode(#"{"state":"ready","threads":[{"id":"thread:mail:d1","source":"mail","title":"Form","needs_reply":false,"received_ts":1799740800,"attention":"deadline","deadline_ts":1800086400},{"id":"thread:mail:d2","source":"mail","title":"Form","deadline_ts":"soon"}]}"#)
        check(deadlineState?.threads.map(\.deadlineTs) == [1_800_086_400, nil], "a thread's deadline decodes; a bad one is none")
        func deadline(_ seconds: Double, read ago: Double) -> ProactiveThread {
            var thread = ProactiveThread(id: "thread:mail:d1", source: "mail", title: "Form", receivedTs: boardNow - ago)
            thread.deadlineTs = boardNow + seconds
            return thread
        }
        check(BriefReady.column(deadline(day, read: 3 * day), now: boardNow) == .actNow,
              "read three days ago, due tomorrow: Act now")
        check(BriefReady.column(deadline(4 * day, read: 3 * day), now: boardNow) == .thisWeek,
              "read three days ago, due in four days: This week")
        check(BriefReady.column(deadline(day, read: 3_600), now: boardNow) == .actNow, "fresh and due tomorrow: Act now")
        check(BriefReady.column(deadline(10 * day, read: 3_600), now: boardNow) == .thisWeek,
              "fresh, due in ten days: still This week, as a fresh read")
        check(BriefReady.column(deadline(10 * day, read: 3 * day), now: boardNow) == .whenever,
              "read long ago, due in ten days: Whenever")
        // Its own to-do, which the board leaves off as the same email, counts by its due date too.
        var formTodo = dueIn(day)
        formTodo.ref = "mail:d1"
        let quietRead = ProactiveThread(id: "thread:mail:d1", source: "mail", title: "Form", receivedTs: boardNow - 3 * day)
        check(BriefReady.emailTodos([formTodo], besides: [quietRead], cards: []).isEmpty, "control: the board hides that to-do")
        check(BriefReady.column(quietRead, todos: [formTodo], now: boardNow) == .actNow,
              "an email whose own to-do is due tomorrow is Act now")
        var otherTodo = formTodo
        otherTodo.ref = "mail:d9"
        check(BriefReady.column(quietRead, todos: [otherTodo, dueIn(nil)], now: boardNow) == .whenever,
              "another email's to-do, or an undated one, leaves it where it was")
        check(BriefReady.column(tabMail, todos: [formTodo], now: boardNow) == .actNow, "a reply stays Act now")
        // Its reply mark: drafted (one tap from sending), Harbor can draft, or none.
        let canAnswer = ProactiveThread(id: "e6", source: "mail", who: "Dana", title: "Lab", needsReply: true,
                                        replyRef: ["message_id": "<m1@x>"])
        check(BriefReady.replyState(card: draftedMail) == .drafted, "a drafted reply is marked drafted")
        check(BriefReady.replyState(card: remindMail) == .none, "a card with no draft is not")
        check(BriefReady.replyState(canAnswer) == .canDraft, "a reply Harbor can write is marked so")
        check(BriefReady.replyState(tabMail) == .none, "no message id: Harbor can't draft it")
        check(BriefReady.replyState(freshRead) == .none, "nothing to answer: no mark")
        check(BriefReady.replyMark(.drafted) == "Reply drafted" && BriefReady.replyMark(.canDraft) == "Harbor can draft"
                && BriefReady.replyMark(.none) == nil, "the mark's words")
        check(BriefReady.replyMarkHelp(.drafted)?.contains("only when you tap Send") == true
                && BriefReady.replyMarkHelp(.canDraft)?.contains("Nothing sends by itself") == true,
              "the mark says nothing goes out without a tap")
        check(BriefReady.draftedCount(2) == "2 drafted" && BriefReady.draftedCount(0) == nil, "ACT NOW counts its drafted replies")

        // The board as an accordion: one section open, Act now by default.
        check(BriefReady.openSection(chosen: nil, counts: [.actNow: 2, .thisWeek: 1]) == .actNow, "Act now opens by default")
        check(BriefReady.openSection(chosen: nil, counts: [.actNow: 0, .thisWeek: 0, .whenever: 4]) == .whenever,
              "Act now empty: the first section with an email opens")
        check(BriefReady.openSection(chosen: nil, counts: [.thisWeek: 3, .whenever: 4]) == .thisWeek,
              "a missing count is empty")
        check(BriefReady.openSection(chosen: .whenever, counts: [.actNow: 2, .whenever: 1]) == .whenever, "the chosen section stays open")
        check(BriefReady.openSection(chosen: .thisWeek, counts: [.actNow: 2, .thisWeek: 0]) == .actNow,
              "a chosen section that emptied gives way to the default")
        check(BriefReady.openSection(chosen: nil, counts: [:]) == .actNow, "nothing anywhere: Act now")
        check(BriefReady.sectionDrafted(.actNow, drafted: 5) == "· 5 drafted" && BriefReady.sectionDrafted(.actNow, drafted: 0) == nil
                && BriefReady.sectionDrafted(.thisWeek, drafted: 2) == nil, "only Act now says how many are drafted, and not 0")
        check(BriefReady.sectionHeader(.actNow, count: 7, drafted: 5) == "ACT NOW 7 · 5 drafted"
                && BriefReady.sectionHeader(.whenever, count: 3, drafted: 0) == "WHENEVER 3", "a section's header")
        check(BriefReady.sectionSpoken(.actNow, count: 7, drafted: 5, open: true) == "Act now, 7 emails, 5 drafted, expanded",
              "an open header's label")
        check(BriefReady.sectionSpoken(.thisWeek, count: 1, drafted: 0, open: false) == "This week, 1 email, collapsed",
              "a folded header's label, one email")
        let folded = ["Avery Brooks", "Library", "Avery Brooks", "", "Campus Rec", "Housing Office", "Career Center"]
        check(BriefReady.senderPreview(folded).names == ["Avery Brooks", "Library", "Campus Rec"], "three distinct senders, in order")
        check(BriefReady.senderPreview(folded).more == 3, "+N counts the emails from anyone else (an unnamed one too)")
        check(BriefReady.senderPreviewText(folded) == "Avery Brooks, Library, Campus Rec +3", "the folded preview")
        check(BriefReady.senderPreviewText(["Riley", "Riley"]) == "Riley", "one sender twice: no +N")
        check(BriefReady.senderPreviewText([]) == "" && BriefReady.senderPreviewText(["", " "]) == "+2", "no names")
        // A row's gist describes the email, never the draft.
        let gistThread = ProactiveThread(id: "thread:mail:g1", source: "mail", who: "Dana", title: "Exam 1",
                                         summary: "  Asks about\nthe early   sitting. ")
        var gistCard = ProactiveCard(id: "c-g", title: "Reply to Dana",
                                     sources: [.init(kind: "mail", ref: "mail:g1", who: "Dana Okafor", quote: "Can you come Tuesday?")],
                                     action: .init(method: "email_reply", draft: "Yes, Tuesday works.",
                                                   recipient: "Dana Okafor <dana@example.edu>"))
        check(BriefReady.rowGist(card: gistCard, thread: gistThread) == "Asks about the early sitting.",
              "a drafted reply's gist is its email's summary, on one line")
        check(BriefReady.rowGist(card: gistCard, thread: nil) == "Can you come Tuesday?", "no thread: the quoted line")
        gistCard.context = "Exam 1 — “Can you come Tuesday?”"
        check(BriefReady.rowGist(card: gistCard, thread: nil) == "“Can you come Tuesday?”",
              "what the reply answers: the quote alone, never \"Subject — “quote\" after the row's own dash")
        gistCard.context = "Exam 1 — “Okay”"
        check(BriefReady.rowGist(card: gistCard, thread: nil) == "Exam 1", "a quote that says little: the subject alone")
        gistCard.context = "Exam 1 — Mon: “Bring the form tomorrow please”"
        check(BriefReady.rowGist(card: gistCard, thread: nil) == "Mon: “Bring the form tomorrow please”", "a dated quote keeps its day")
        gistCard.context = "Exam 1 — “The room … has moved”"
        check(BriefReady.rowGist(card: gistCard, thread: nil) == "Exam 1", "a quote with a hole: the subject")
        check(BriefReady.answers("Just a subject") == "Just a subject" && BriefReady.answers("") == "", "a plain context stays")
        gistCard.context = "Exam 1 — “Can you come Tuesday?”"
        check(BriefReady.rowGist(card: ProactiveCard(id: "c-bare", title: "Reply to Jo"), thread: nil) == "Reply to Jo", "else the title")
        check(!BriefReady.rowGist(card: gistCard, thread: gistThread).contains("Tuesday works"), "never the draft")
        check(BriefReady.rowGist(ProactiveThread(id: "e", source: "mail", title: "Lab", summary: "")) == "Lab"
                && BriefReady.rowGist(gistThread) == "Asks about the early sitting.", "an email's gist: summary, else subject")
        check(BriefReady.rowGist(ProactiveTodo(id: "t", title: "Form", source: "mail", quote: "sign it")) == "sign it"
                && BriefReady.rowGist(ProactiveTodo(id: "t", title: "Form", source: "mail")) == "Form", "a to-do's gist: quote, else title")
        // No sender twice, no holes.
        check(BriefReady.gistText("Robin Vale emailed: Lab 2 moved to Friday.", sender: "Robin Vale") == "Lab 2 moved to Friday.",
              "\"<Sender> emailed:\" is dropped: the row already names them")
        check(BriefReady.gistText("robin vale wrote: see the new slides", sender: " Robin Vale ") == "see the new slides"
                && BriefReady.gistText("Robin Vale texted you: running late", sender: "Robin Vale") == "running late"
                && BriefReady.gistText("Robin Vale sent — the signed form", sender: "Robin Vale") == "the signed form",
              "any case, trimmed, other verbs, \"you\", a dash")
        check(BriefReady.gistText("Robin Vale emailed: Lab 2", sender: "Kit Moss") == "Robin Vale emailed: Lab 2",
              "another name stays")
        check(BriefReady.gistText("Robin Vale says the lab is open", sender: "Robin Vale") == "Robin Vale says the lab is open",
              "a sentence that only starts with the name stays")
        check(BriefReady.gistText("Robin Vale emailed you.", sender: "Robin Vale") == nil, "nothing but who wrote: the next candidate")
        check(BriefReady.gistText("Note: the … for this form is posted online", sender: "") == nil
                && BriefReady.gistText("See the notes... then sign", sender: "") == nil, "a hole in the middle")
        check(BriefReady.gistText("The slides are up…", sender: "") == "The slides are up…"
                && BriefReady.gistText("Bring the form...", sender: "") == "Bring the form..."
                && BriefReady.gistText("“Bring the form…”", sender: "") == "“Bring the form…”", "an ellipsis at the end is fine")
        check(BriefReady.rowGist(ProactiveThread(id: "h", source: "mail", who: "Robin Vale", title: "Lab 2 room",
                                                 summary: "Robin Vale emailed: Lab 2 room."), sender: "Robin Vale") == "Lab 2 room.",
              "an email's summary loses its sender")
        check(BriefReady.rowGist(ProactiveThread(id: "h", source: "mail", title: "Lab 2 room",
                                                 summary: "The … for Lab 2 is posted"), sender: "Robin Vale") == "Lab 2 room",
              "a summary with a hole: the subject")
        check(BriefReady.rowGist(ProactiveThread(id: "h", source: "mail", summary: "The … for Lab 2 is posted"), sender: "")
                == "The … for Lab 2 is posted", "nothing else to show: the summary as it is, never blank")
        check(BriefReady.rowGist(ProactiveTodo(id: "t", title: "Form", source: "mail", quote: "sign … by noon")) == "Form",
              "a to-do's quote with a hole: its title")
        // The service's own gist wins when it sends one.
        let gisted = ProactiveThread(id: "g", source: "mail", who: "Robin Vale", title: "Lab 2",
                                     summary: "Robin Vale emailed: Lab 2.", gist: "  Lab 2 moves to the east building on Friday. ")
        check(BriefReady.rowGist(gisted, sender: "Robin Vale") == "Lab 2 moves to the east building on Friday.", "the gist wins")
        check(BriefReady.rowGist(ProactiveThread(id: "g", source: "mail", title: "Lab 2", summary: "", gist: "  ")) == "Lab 2",
              "a blank gist falls back")
        check(BriefReady.rowGist(card: gistCard, thread: gisted) == "Lab 2 moves to the east building on Friday.",
              "a drafted reply's gist is its thread's gist first")
        func decodedGist(_ json: String) -> String?? {
            (try? JSONDecoder().decode(ProactiveThread.self, from: Data(json.utf8))).map(\.gist)
        }
        check(decodedGist(#"{"id": "a", "gist": " One line. "}"#) == .some("One line."), "a gist decodes, trimmed")
        check(decodedGist(#"{"id": "a"}"#) == .some(nil) && decodedGist(#"{"id": "a", "gist": null}"#) == .some(nil)
                && decodedGist(#"{"id": "a", "gist": 7}"#) == .some(nil) && decodedGist(#"{"id": "a", "gist": ["x"]}"#) == .some(nil)
                && decodedGist(#"{"id": "a", "gist": "  "}"#) == .some(nil),
              "a missing, null, mistyped or blank gist is nil, and the thread still decodes")

        // Analyze now: a labelled button in the empty state, one rule for it and the header's sparkle.
        let idle = BriefReady.analyzeControl(busy: false), running = BriefReady.analyzeControl(busy: true)
        check(idle.label == "Analyze now" && idle.enabled && !idle.spinner, "idle: Analyze now, enabled")
        check(idle.help == "Analyze your mail and texts now" && idle.spoken == idle.help, "its tooltip and label")
        check(running.label == "Analyzing…" && !running.enabled && running.spinner,
              "while a cycle runs: Analyzing…, a spinner, and a second tap can't start another")
        check(BriefReady.showsAnalyzeButton(building: false) && !BriefReady.showsAnalyzeButton(building: true),
              "the button shows wherever a cycle can be asked for, not while the Brief is still being built")
        // One running cycle, one status: no Analyze now control, labelled or the sparkle, beside it.
        check(BriefReady.showsAnalyze(building: false, busy: false), "idle: Analyze now shows")
        check(!BriefReady.showsAnalyze(building: true, busy: false) && !BriefReady.showsAnalyze(building: true, busy: true),
              "while the Brief is building, no Analyze now control shows")
        check(!BriefReady.showsAnalyze(building: false, busy: true), "nor while a cycle runs or a tap is waiting")
        for building in [false, true] {
            for busy in [false, true] where building || busy {
                check(!BriefReady.showsAnalyze(building: building, busy: busy) || BriefReady.analyzeControl(busy: busy).enabled == false,
                      "never a visible, enabled Analyze now beside a running cycle (building \(building), busy \(busy))")
                check(!(BriefReady.showsAnalyzeButton(building: building) && building), "nor the labelled button while building")
            }
        }
        check(BriefReady.emptyLine("Harbor hasn't read your mail and texts yet. Tap Analyze now.", withButton: true)
                == "Harbor hasn't read your mail and texts yet.", "beside the button, the line doesn't say to tap it")
        check(BriefReady.emptyLine("Not caught up yet. Tap ✦ to read your mail and texts.", withButton: true)
                == "Not caught up yet.", "nor to tap the sparkle")
        check(BriefReady.emptyLine("Not caught up yet. Tap ✦ to read your mail and texts.", withButton: false)
                == "Not caught up yet. Tap ✦ to read your mail and texts.", "without the button, the line as it was")
        check(BriefReady.emptyLine("Tap Analyze now.", withButton: true) == "Tap Analyze now.", "never blank")
        check(BriefReady.emptyLine("Checked 49 · 10:24 AM. Nothing new.", withButton: true) == "Checked 49 · 10:24 AM. Nothing new.",
              "any other line stays")

        // Folding: the open section's header folds it; every section can fold.
        let some: [BriefReady.EmailColumn: Int] = [.actNow: 2, .thisWeek: 3, .whenever: 0]
        check(BriefReady.sectionChoice(nil) == .unset && BriefReady.sectionChoice("folded") == .allFolded
                && BriefReady.sectionChoice("thisWeek") == .open(.thisWeek) && BriefReady.sectionChoice("bogus") == .unset,
              "the stored choice reads back")
        check([BriefReady.SectionChoice.unset, .allFolded, .open(.whenever)].allSatisfy {
                  BriefReady.sectionChoice(BriefReady.sectionRaw($0)) == $0 }, "and writes as it reads")
        check(BriefReady.shownSection(.unset, counts: some) == .actNow, "nothing chosen yet: the default opens")
        check(BriefReady.shownSection(.allFolded, counts: some) == nil, "folded by the person: nothing springs back open")
        check(BriefReady.shownSection(.open(.whenever), counts: some) == .actNow, "a chosen section that emptied gives way")
        check(BriefReady.tapSection(.actNow, choice: .unset, counts: some, emailIn: nil)
                == .init(choice: .allFolded, closesEmail: false), "the open (default) section's header folds it")
        check(BriefReady.tapSection(.thisWeek, choice: .open(.thisWeek), counts: some, emailIn: nil)?.choice == .allFolded,
              "a chosen section's header folds it")
        check(BriefReady.tapSection(.thisWeek, choice: .allFolded, counts: some, emailIn: nil)
                == .init(choice: .open(.thisWeek), closesEmail: false), "a folded header opens its section")
        check(BriefReady.tapSection(.thisWeek, choice: .unset, counts: some, emailIn: nil)?.choice == .open(.thisWeek),
              "and folds the one that was open")
        check(BriefReady.tapSection(.whenever, choice: .unset, counts: some, emailIn: nil) == nil
                && BriefReady.tapSection(.whenever, choice: .allFolded, counts: some, emailIn: nil) == nil,
              "an empty section never opens")
        check(BriefReady.tapSection(.actNow, choice: .unset, counts: some, emailIn: .actNow)?.closesEmail == true,
              "folding the opened email's section closes its card")
        check(BriefReady.tapSection(.thisWeek, choice: .unset, counts: some, emailIn: .actNow)?.closesEmail == true,
              "opening another section closes the card")
        check(BriefReady.tapSection(.thisWeek, choice: .allFolded, counts: some, emailIn: .thisWeek)?.closesEmail == false,
              "opening the card's own section keeps it")
        check(BriefReady.tapSection(.actNow, choice: .open(.actNow), counts: some, emailIn: .thisWeek)?.closesEmail == false,
              "folding a section the card isn't in keeps it")

        check(BriefReady.rowSpoken(reply: .drafted, sender: "Dana", gist: "Asks about Exam 1") == "Reply drafted. Dana. Asks about Exam 1"
                && BriefReady.rowSpoken(reply: .canDraft, sender: "Sam", gist: "Coffee") == "Sam. Coffee"
                && BriefReady.rowSpoken(reply: .none, sender: "", gist: "Coffee") == "Coffee", "a row's label")
        check(BriefReady.sectionRows(emailOpen: false) == 6 && BriefReady.sectionRows(emailOpen: true) == 3,
              "fewer rows while an email is open above the board")
        check(BriefReady.rowsShown(total: 10, limit: 6) == (6, 4) && BriefReady.rowsShown(total: 2, limit: 6) == (2, 0)
                && BriefReady.rowsShown(total: 0, limit: 3) == (0, 0), "rows shown and N more")

        // The opened email: ✕ means close on the board, Dismiss or Clear on Ready.
        check(BriefReady.headGlyph(.card, onBoard: true) == .init(help: "Close this email", spoken: "Close this email")
                && BriefReady.headGlyph(.todo, onBoard: true)?.spoken == "Close this email"
                && BriefReady.headGlyph(.email, onBoard: true)?.spoken == "Close this email",
              "on the Emails board every opened page's ✕ closes it")
        check(BriefReady.headGlyph(.card, onBoard: false) == .init(help: "Dismiss: Harbor won't bring this one back", spoken: "Dismiss"),
              "on Ready a card's ✕ is still Dismiss")
        check(BriefReady.headGlyph(.todo, onBoard: false) == .init(help: "Clear: take it off your to-dos", spoken: "Clear"),
              "on Ready a to-do's ✕ is still Clear")
        check(BriefReady.headGlyph(.email, onBoard: false) == nil, "an email page on Ready has no ✕")
        check(BriefReady.letGo(.card)?.spoken == "Dismiss" && BriefReady.letGo(.todo)?.spoken == "Clear" && BriefReady.letGo(.email) == nil,
              "on the board Dismiss and Clear move to the action row; an email keeps Done")
        check(BriefReady.letGo(.card) == BriefReady.headGlyph(.card, onBoard: false)
                && BriefReady.letGo(.todo) == BriefReady.headGlyph(.todo, onBoard: false),
              "the moved buttons say what Ready's ✕ says")
        // Who sent it and when.
        check(BriefReady.address("Dana Okafor <dana@example.edu>") == "dana@example.edu"
                && BriefReady.address("dana@example.edu") == "dana@example.edu"
                && BriefReady.address("Dana Okafor") == "" && BriefReady.address("\"Okafor, Dana\" <d@x.edu>") == "d@x.edu"
                && BriefReady.address("Dana <not an address>") == "", "an address, from either form")
        check(BriefReady.addressName("\"Okafor, Dana\" <d@x.edu>") == "Okafor, Dana" && BriefReady.addressName("d@x.edu") == ""
                && BriefReady.addressName("Dana") == "Dana", "the name beside an address")
        check(BriefReady.cardSender(gistCard) == ("Dana Okafor", "dana@example.edu"), "a reply's sender and the address it goes to")
        let noSource = ProactiveCard(id: "c-n", title: "Reply", action: .init(method: "email_reply", recipient: "Pat Lin <pat@example.com>"))
        check(BriefReady.cardSender(noSource) == ("Pat Lin", "pat@example.com"), "no source: the name from the recipient")
        let textReply = ProactiveCard(id: "c-t", title: "Reply", sources: [.init(kind: "messages", who: "Jo")],
                                      action: .init(method: "text_reply", recipient: "+15550100"))
        check(BriefReady.cardSender(textReply) == ("Jo", ""), "a text reply's recipient is no email address")
        check(BriefReady.senderLine(name: "Dana Okafor", address: "dana@example.edu") == "Dana Okafor · dana@example.edu"
                && BriefReady.senderLine(name: "Dana", address: "") == "Dana"
                && BriefReady.senderLine(name: "", address: "dana@example.edu") == "dana@example.edu"
                && BriefReady.senderLine(name: "d@x.edu", address: "D@X.edu") == "d@x.edu"
                && BriefReady.senderLine(name: " ", address: "") == nil, "the sender line")
        check(BriefReady.senderSpoken(name: "Dana Okafor", address: "dana@example.edu") == "From Dana Okafor, dana@example.edu"
                && BriefReady.senderSpoken(name: "", address: "") == nil, "the sender line's label")
        check(BriefReady.arrivedLine("9:14 AM") == "Arrived 9:14 AM" && BriefReady.arrivedLine("Mon") == "Arrived Mon"
                && BriefReady.arrivedLine("") == nil, "when it arrived")
        let older = ProactiveThread(id: "thread:mail:g1", source: "mail", title: "Exam 1", summary: "older", receivedTs: 100)
        let newer = ProactiveThread(id: "t-other", source: "mail", title: "Re: Exam 1", summary: "newer", receivedTs: 200,
                                    replyRef: ["message_id": "<m9@x>"])
        var bothCard = gistCard
        bothCard.replyRef = ["message_id": "<m9@x>"]
        check(BriefReady.cardThread(gistCard, threads: [older, newer])?.summary == "older", "a reply's thread by its source's ref")
        check(BriefReady.cardThread(bothCard, threads: [older, newer])?.summary == "newer", "the latest of the threads it names")
        check(BriefReady.cardThread(noSource, threads: [older, newer]) == nil, "none named: no thread")
        check(BriefReady.cardSubject(gistCard, thread: older) == "Exam 1" && BriefReady.cardSubject(gistCard, thread: nil) == nil
                && BriefReady.cardSubject(ProactiveCard(id: "c", title: "Exam 1"), thread: older) == nil,
              "the subject, unless there is none or the title already says it")
        check(BriefReady.cardExcerpt(gistCard, thread: older) == "older"
                && BriefReady.cardExcerpt(ProactiveCard(id: "c", title: "T"), thread: nil) == nil, "the excerpt, never the title")
        check(BriefReady.openedExcerptLines == 4 && BriefReady.openedDraftLines == 3, "four lines of the email, three of the draft")
        // A reply the service holds locked (its send wasn't confirmed, and the app may have been
        // relaunched since) shows as one that may have gone out: no Send, no "Reply drafted".
        let lockedCards = decode("""
        {"state":"ready","cards":[{"id":"c-lock","title":"Reply to Dana","sources":[{"kind":"mail","ref":"mail:x1","who":"Dana"}],
          "action":{"method":"email_reply","draft":"Hi Dana","locked":"unknown"}},
         {"id":"c-open","title":"Reply to Jo","action":{"method":"text_reply","draft":"ok"}},
         {"id":"c-rem","title":"Remind me","action":{"method":"reminder","locked":"unknown"}}]}
        """)?.cards ?? []
        check(lockedCards.map { $0.action?.locked ?? "-" } == ["unknown", "", "unknown"], "a card's lock decodes")
        check(lockedCards.map { $0.action?.isUnconfirmed == true } == [true, false, false], "only a locked reply is unconfirmed")
        check(lockedCards.first?.action?.lockedLine == "Harbor couldn't confirm the reply. Check Mail before trying again."
                && lockedCards.dropFirst().allSatisfy { $0.action?.lockedLine == nil }, "a locked reply says where to check")
        let lockedMarks: [BriefReady.ReplyState] = lockedCards.map { BriefReady.replyState(card: $0) }
        check(lockedMarks == [.none, .drafted, .none], "a locked reply is not marked drafted: \(lockedMarks)")
        check(ProactiveCard.Action(method: "text_reply", draft: "ok", locked: "unknown").lockedLine
                == ProactiveOutcome.unconfirmedLine(method: "text_reply"), "a locked text says to check Messages")
        // A text Messages marked Not Delivered is locked by the service too: no Send after a
        // relaunch, and the first answer in the session is not a plain "try again".
        let notDelivered = decode("""
        {"state":"ready","cards":[{"id":"c-nd","title":"Reply to Jo","action":{"method":"text_reply","draft":"ok","locked":"not_delivered"}}]}
        """)?.cards ?? []
        check(notDelivered.first?.action?.isUnconfirmed == true
                && notDelivered.first?.action?.lockedLine == ProactiveOutcome.notDeliveredLine
                && BriefReady.replyState(card: notDelivered[0]) == .none,
              "a text marked Not Delivered offers no Send and says so")
        check(ProactiveCard.Action(method: "reminder", locked: "not_delivered").lockedLine == nil,
              "only a reply is held for Not Delivered")
        let undelivered = ProactiveOutcome.parse(Data(#"{"ok":false,"status":"not_delivered","error":"Messages shows it as Not Delivered. Check Messages before trying again."}"#.utf8))
        check(undelivered.refusal(method: "text_reply") == .unconfirmed("Messages shows it as Not Delivered. Check Messages before trying again."),
              "a Not Delivered send offers no second Send")

        do {
            // Ready's large card in two groups: Today (arrived since local midnight) and Earlier.
            var tokyo = Calendar(identifier: .gregorian)
            tokyo.timeZone = TimeZone(identifier: "Asia/Tokyo")!
            // 2026-03-10 00:00 in Tokyo (UTC+9) is 2026-03-09 15:00 UTC.
            let midnight: Double = tokyo.date(from: DateComponents(year: 2026, month: 3, day: 10))!.timeIntervalSince1970
            check(midnight == 1_773_068_400, "the fixed Tokyo midnight: \(midnight)")
            let noon = Date(timeIntervalSince1970: midnight + 12 * 3600)
            check(BriefReady.pageGroup(arrived: midnight, now: noon, calendar: tokyo) == .today, "midnight itself is Today")
            check(BriefReady.pageGroup(arrived: midnight + 1, now: noon, calendar: tokyo) == .today, "a second after midnight is Today")
            check(BriefReady.pageGroup(arrived: midnight - 1, now: noon, calendar: tokyo) == .earlier, "a second before midnight is Earlier")
            // Just after midnight, yesterday evening is already Earlier.
            check(BriefReady.pageGroup(arrived: midnight - 1, now: Date(timeIntervalSince1970: midnight + 1), calendar: tokyo) == .earlier,
                  "a minute into the day, the evening before is Earlier")
            var utc = Calendar(identifier: .gregorian)
            utc.timeZone = TimeZone(identifier: "UTC")!
            check(BriefReady.pageGroup(arrived: midnight + 1, now: noon, calendar: utc) == .earlier,
                  "Today in Tokyo is Earlier by UTC's midnight: the calendar's zone decides")
            check(BriefReady.pageGroup(arrived: nil, now: noon, calendar: tokyo) == .earlier, "no time is Earlier")
            check(BriefReady.pageGroup(arrived: 0, now: noon, calendar: tokyo) == .earlier, "a zero time is Earlier")
            check(BriefReady.pageGroup(arrived: -5, now: noon, calendar: tokyo) == .earlier, "a negative time is Earlier")
            check(BriefReady.pageGroup(arrived: .nan, now: noon, calendar: tokyo) == .earlier, "a NaN time is Earlier")
            check(BriefReady.pageGroup(arrived: .infinity, now: noon, calendar: tokyo) == .earlier, "an infinite time is Earlier")
            check(BriefReady.pageGroup(arrived: midnight + 3 * 86_400, now: noon, calendar: tokyo) == .today, "a future time is Today")

            // When each page's source arrived.
            let arrivedThreads: [ProactiveThread] = [
                ProactiveThread(id: "thread:m-new", source: "mail", who: "Avery Example", receivedTs: midnight + 60,
                                replyRef: ["message_id": "<new@example.com>"]),
                ProactiveThread(id: "thread:m-old", source: "mail", who: "Blake Example", receivedTs: midnight - 3600,
                                replyRef: ["message_id": "<old@example.com>"]),
                ProactiveThread(id: "thread:t-none", source: "messages", who: "Casey Example"),
            ]
            check(BriefReady.arrival(arrivedThreads[0]) == midnight + 60 && BriefReady.arrival(arrivedThreads[2]) == nil,
                  "a thread's own received time")
            var bySource = ProactiveCard(id: "c-src", sources: [.init(kind: "mail", ref: "m-new", who: "Avery Example")])
            check(BriefReady.arrival(card: bySource, threads: arrivedThreads) == midnight + 60, "a card by its source's thread")
            bySource.sources = [.init(kind: "mail", ref: "m-old"), .init(kind: "mail", ref: "m-new")]
            check(BriefReady.arrival(card: bySource, threads: arrivedThreads) == midnight + 60, "a card by its latest source")
            var byMessage = ProactiveCard(id: "c-msg", sources: [.init(kind: "mail", ref: "elsewhere")])
            byMessage.replyRef = ["message_id": "<old@example.com>"]
            check(BriefReady.arrival(card: byMessage, threads: arrivedThreads) == midnight - 3600, "a card by its reply's message")
            check(BriefReady.arrival(card: ProactiveCard(id: "c-none", meta: "REMINDER"), threads: arrivedThreads) == nil,
                  "a card naming no thread has no time")
            // A drafted reply whose thread isn't listed (cut, cleared, or not in this read): its own time.
            var unlisted = ProactiveCard(id: "c-own", sources: [.init(kind: "mail", ref: "m-gone")],
                                         action: .init(method: "email_reply", draft: "Sure."))
            check(BriefReady.arrival(card: unlisted, threads: arrivedThreads) == nil, "an unlisted thread and no own time: nil (Earlier)")
            unlisted.receivedTs = midnight + 600
            check(BriefReady.arrival(card: unlisted, threads: arrivedThreads) == midnight + 600, "an unlisted thread: the card's own time")
            unlisted.sources = [.init(kind: "mail", ref: "m-old")]
            check(BriefReady.arrival(card: unlisted, threads: arrivedThreads) == midnight - 3600,
                  "the listed thread's time comes before the card's own")
            unlisted.sources = [.init(kind: "messages", ref: "t-none")]
            check(BriefReady.arrival(card: unlisted, threads: arrivedThreads) == midnight + 600,
                  "a listed thread with no time falls back to the card's own")
            unlisted.receivedTs = 0
            check(BriefReady.arrival(card: unlisted, threads: [arrivedThreads[2]]) == nil, "a zero own time is no time")
            let decodedCard = try! JSONDecoder().decode(ProactiveCard.self, from: Data(
                #"{"id":"c-json","received_ts":1773069000.5,"sources":[{"kind":"mail","ref":"m-x"}]}"#.utf8))
            check(decodedCard.receivedTs == 1_773_069_000.5, "a card decodes its received_ts")
            let badCard = try! JSONDecoder().decode(ProactiveCard.self, from: Data(#"{"id":"c-bad","received_ts":"soon"}"#.utf8))
            check(badCard.receivedTs == nil && badCard.id == "c-bad", "an unreadable received_ts is no time, the card still decodes")
            let negativeCard = try! JSONDecoder().decode(ProactiveCard.self, from: Data(#"{"id":"c-neg","received_ts":-4}"#.utf8))
            check(negativeCard.receivedTs == nil, "a negative received_ts is no time")
            var madeFrom = ProactiveTodo(id: "td-1", title: "Send the form", source: "mail", dueTs: midnight + 86_400)
            check(BriefReady.arrival(todo: madeFrom, threads: arrivedThreads) == nil,
                  "a to-do with no ref has no time: its due time is not when it arrived")
            madeFrom.ref = "m-old"
            check(BriefReady.arrival(todo: madeFrom, threads: arrivedThreads) == midnight - 3600, "a to-do by its thread")
            madeFrom.ref = "gone"
            check(BriefReady.arrival(todo: madeFrom, threads: arrivedThreads) == nil, "a to-do whose thread isn't listed has no time")

            // A stable partition, in the pages' own order.
            let mixed = BriefReady.PageGroups([("a", midnight - 10), ("b", midnight + 10), ("c", nil), ("d", midnight + 20),
                                               ("e", 0), ("f", midnight + 30)], now: noon, calendar: tokyo)
            check(mixed.today == ["b", "d", "f"] && mixed.earlier == ["a", "c", "e"] && mixed.order == ["b", "d", "f", "a", "c", "e"],
                  "Today then Earlier, each in the pages' order: \(mixed.order)")
            check(mixed.showsSwitch && mixed.opening == "b" && mixed.first(of: .earlier) == "a", "the opening page is Today's first")
            check(mixed.group(of: "c") == .earlier && mixed.group(of: "f") == .today && mixed.group(of: "zz") == nil, "a page's group")

            // The large card's top: the same rows and parts on a Today page as on an Earlier one,
            // for any kind of page and any length of meta line (headRows never sees the page).
            let fullRow: [BriefReady.HeadPart] = [.tag, .meta, .groupSwitch, .pager, .trailing]
            let onlyEarlierRows = BriefReady.PageGroups(today: [], earlier: ["x", "y", "z"])
            let onlyTodayRows = BriefReady.PageGroups(today: ["p", "q"], earlier: [])
            check(Set(mixed.order.map { mixed.group(of: $0) }).count == 2
                    && BriefReady.headRows(pages: mixed.order.count, groups: mixed, sideBySide: false) == [fullRow],
                  "stacked, Today and Earlier pages alike: ONE row of tag, meta, switch, pager, then the card's buttons")
            check(BriefReady.headRows(pages: 3, groups: onlyEarlierRows, sideBySide: false) == [fullRow]
                    && BriefReady.headRows(pages: 2, groups: onlyTodayRows, sideBySide: false) == [fullRow],
                  "all Earlier or all Today: the same one row")
            let narrowRows: [[BriefReady.HeadPart]] = [[.groupSwitch], [.tag, .meta, .pager, .trailing]]
            check(BriefReady.headRows(pages: mixed.order.count, groups: mixed, sideBySide: true) == narrowRows
                    && BriefReady.headRows(pages: 3, groups: onlyEarlierRows, sideBySide: true) == narrowRows
                    && BriefReady.headRows(pages: 2, groups: onlyTodayRows, sideBySide: true) == narrowRows,
                  "side by side: the switch always on the row above, for both groups")
            for wide in [false, true] {
                check(BriefReady.headRows(pages: 1, groups: BriefReady.PageGroups(today: [], earlier: ["only"]), sideBySide: wide)
                        == [[.tag, .meta, .trailing]], "one page: no switch, no pager (side by side \(wide))")
                check(BriefReady.headRows(pages: 3, groups: BriefReady.PageGroups.ungrouped(["m1", "m2", "m3"]), sideBySide: wide)
                        == [[.tag, .meta, .pager, .trailing]], "a plain list (the Emails tab): the pager, no switch")
            }
            check(BriefReady.headButtonSlots == 2, "room for Later and ✕, so the switch doesn't shift on a card with ✕ alone")

            // The counter, within the group shown.
            check(mixed.counter("d") == (2, 3) && mixed.counterText("d") == "2 of 3", "Today's second of three")
            check(mixed.counter("e") == (3, 3) && mixed.counterText("a") == "1 of 3", "Earlier counts on its own")
            check(mixed.counterLabel("d") == "Today, card 2 of 3" && mixed.counterLabel("a") == "Earlier, card 1 of 3",
                  "the counter says its group")

            // Stepping: within a group, across at the inner ends, wrapping at the outer ones.
            check(mixed.step(from: "b", by: 1) == "d" && mixed.step(from: "d", by: -1) == "b", "within Today")
            check(mixed.step(from: "f", by: 1) == "a", "Next past Today's last is Earlier's first")
            check(mixed.step(from: "a", by: -1) == "f", "Previous before Earlier's first is Today's last")
            check(mixed.step(from: "e", by: 1) == "b", "Next on Earlier's last wraps to Today's first")
            check(mixed.step(from: "b", by: -1) == "e", "Previous on Today's first wraps to Earlier's last")
            check(mixed.arrowLabel(from: "f", by: 1) == "Next card, Earlier" && mixed.arrowLabel(from: "a", by: -1) == "Previous card, Today",
                  "an arrow that crosses says where it goes")
            check(mixed.arrowLabel(from: "e", by: 1) == "Next card, Today" && mixed.arrowLabel(from: "b", by: -1) == "Previous card, Earlier",
                  "a wrap that crosses says so too")
            check(mixed.arrowLabel(from: "b", by: 1) == "Next card" && mixed.arrowLabel(from: "d", by: -1) == "Previous card",
                  "an arrow within the group says only that")

            // One group empty: the switch still shows, the empty segment "Today 0" can't be chosen.
            let onlyToday = BriefReady.PageGroups(today: ["p", "q"], earlier: [])
            check(onlyToday.showsSwitch && onlyToday.step(from: "q", by: 1) == "p" && onlyToday.step(from: "p", by: -1) == "q",
                  "Today alone: the switch shows and the pages wrap within Today")
            check(onlyToday.counterText("q") == "2 of 2" && onlyToday.counterLabel("q") == "Today, card 2 of 2"
                  && onlyToday.arrowLabel(from: "q", by: 1) == "Next card" && onlyToday.metaGroup("q") == .today,
                  "Today alone: the counter within Today, its label and NEW on the meta line")
            check(onlyToday.isEmpty(.earlier) && !onlyToday.isEmpty(.today) && onlyToday.first(of: .earlier) == nil
                  && onlyToday.segmentTitle(.earlier) == "Earlier 0" && onlyToday.segmentLabel(.earlier) == "Earlier, no pages",
                  "the empty Earlier segment: 0, said as no pages, nothing to show")
            let onlyEarlier = BriefReady.PageGroups(today: [], earlier: ["x", "y", "z"])
            check(onlyEarlier.showsSwitch && onlyEarlier.opening == "x" && onlyEarlier.step(from: "z", by: 1) == "x"
                  && onlyEarlier.step(from: "x", by: -1) == "z" && onlyEarlier.counterText("y") == "2 of 3",
                  "Earlier alone: the switch shows; it opens on its first and wraps within itself")
            check(onlyEarlier.segmentTitle(.today) == "Today 0" && onlyEarlier.segmentLabel(.today) == "Today, no pages"
                  && onlyEarlier.isEmpty(.today) && onlyEarlier.first(of: .today) == nil
                  && onlyEarlier.segmentTitle(.earlier) == "Earlier 3",
                  "all Earlier: the switch reads Today 0 | Earlier 3 and Today can't be chosen")
            check(onlyEarlier.metaGroup("y") == .earlier && onlyEarlier.counterLabel("y") == "Earlier, card 2 of 3"
                  && onlyEarlier.arrowLabel(from: "z", by: 1) == "Next card",
                  "all Earlier: EARLIER on the meta line, the counter says its group, the wrap stays in Earlier")
            // Neither shown nor step ever lands in the empty group.
            let earlierSteps = (-4...4).compactMap { onlyEarlier.step(from: "y", by: $0) }
            check(!earlierSteps.isEmpty && earlierSteps.allSatisfy { onlyEarlier.group(of: $0) == .earlier },
                  "every step from an Earlier page stays in Earlier: \(earlierSteps)")
            check([nil, "x", "gone", "zz"].allSatisfy { hero in
                      onlyEarlier.shown(hero: hero, remembered: ["gone", "x", "y", "z"]).flatMap(onlyEarlier.group(of:)) == .earlier
                  } && onlyToday.shown(hero: "gone", remembered: ["q", "gone"]).flatMap(onlyToday.group(of:)) == .today,
                  "the page shown is always in a group that has pages")
            // Exactly one page: no switch, no pager, but the meta line still says its group.
            let single = BriefReady.PageGroups(today: [], earlier: ["only"])
            check(!single.showsSwitch && single.metaGroup("only") == .earlier && single.shown(hero: nil, remembered: []) == "only",
                  "one Earlier page: no switch, EARLIER on its meta line")
            let singleToday = BriefReady.PageGroups([("new-one", midnight + 5)], now: noon, calendar: tokyo)
            check(!singleToday.showsSwitch && singleToday.metaGroup("new-one") == .today, "one Today page: no switch, NEW on its meta line")
            let none = BriefReady.PageGroups(today: [], earlier: [])
            check(!none.showsSwitch && none.opening == nil && none.step(from: "x", by: 1) == nil
                  && none.shown(hero: "x", remembered: ["x"]) == nil, "no pages: no switch, nothing shown")
            // A plain list (the Emails tab's pager): no switch, no group words, one counter over every page.
            let plain = BriefReady.PageGroups.ungrouped(["m1", "m2", "m3"])
            check(!plain.showsSwitch && plain.metaGroup("m2") == nil && plain.counterText("m3") == "3 of 3"
                  && plain.counterLabel("m2") == "Card 2 of 3" && plain.arrowLabel(from: "m3", by: 1) == "Next card"
                  && plain.step(from: "m3", by: 1) == "m1",
                  "a plain list: as it always was")

            // A group of one: the arrows still cross.
            let lone = BriefReady.PageGroups(today: ["t"], earlier: ["e1", "e2", "e3"])
            check(lone.showsSwitch && lone.counterText("t") == "1 of 1" && lone.counterLabel("t") == "Today, card 1 of 1",
                  "Today's one page counts 1 of 1")
            check(lone.step(from: "t", by: 1) == "e1" && lone.step(from: "t", by: -1) == "e3"
                  && lone.step(from: "e1", by: -1) == "t" && lone.step(from: "e3", by: 1) == "t",
                  "a lone Today page steps across both ways")
            let loneEarlier = BriefReady.PageGroups(today: ["t1", "t2"], earlier: ["e"])
            check(loneEarlier.step(from: "t2", by: 1) == "e" && loneEarlier.step(from: "e", by: 1) == "t1"
                  && loneEarlier.step(from: "e", by: -1) == "t2" && loneEarlier.step(from: "t1", by: -1) == "e"
                  && loneEarlier.counterText("e") == "1 of 1", "a lone Earlier page steps across both ways")

            // The page shown: the chosen one; nothing chosen, the opening; once it left, the next after it.
            check(mixed.shown(hero: nil, remembered: []) == "b" && mixed.shown(hero: "c", remembered: []) == "c",
                  "nothing chosen opens on Today's first; a chosen page shows")
            check(BriefReady.PageGroups(today: [], earlier: ["x"]).shown(hero: nil, remembered: []) == "x",
                  "with Today empty, Earlier's first opens")
            let before = ["b", "d", "f", "a", "c", "e"]
            let dLeft = BriefReady.PageGroups(today: ["b", "f"], earlier: ["a", "c", "e"])
            check(dLeft.shown(hero: "d", remembered: before) == "f", "after a page leaves, the next in its group")
            let fLeft = BriefReady.PageGroups(today: ["b", "d"], earlier: ["a", "c", "e"])
            check(fLeft.shown(hero: "f", remembered: before) == "a", "after Today's last leaves, Earlier's first")
            let eLeft = BriefReady.PageGroups(today: ["b", "d", "f"], earlier: ["a", "c"])
            check(eLeft.shown(hero: "e", remembered: before) == "b", "after Earlier's last leaves, Today's first")
            check(dLeft.shown(hero: "d", remembered: []) == "b" && dLeft.shown(hero: "zz", remembered: before) == "b",
                  "a chosen page never seen falls back to the opening page")

            // The switch's words, the segments' labels and the meta line.
            check(mixed.segmentTitle(.today) == "Today 3" && mixed.segmentTitle(.earlier) == "Earlier 3",
                  "the segments' words")
            check(lone.segmentLabel(.today) == "Today, 1 card" && lone.segmentLabel(.earlier) == "Earlier, 3 cards",
                  "a segment says its group and how many")
            check(mixed.metaGroup("b") == .today && mixed.metaGroup("a") == .earlier && mixed.metaGroup("zz") == nil,
                  "the meta line's group while the switch shows")
            check(!mixed.isEmpty(.today) && !mixed.isEmpty(.earlier) && mixed.segmentLabel(.today) == "Today, 3 cards",
                  "both groups have pages: both segments can be chosen")
            check(mixed.segmentHelp(.earlier, chosen: false) == "Show what arrived before today"
                  && mixed.segmentHelp(.today, chosen: false) == "Show what arrived today",
                  "an unchosen segment's tooltip says what a tap shows")
            check(mixed.segmentHelp(.today, chosen: true) == "Showing what arrived today"
                  && mixed.segmentHelp(.earlier, chosen: true) == "Showing what arrived before today",
                  "the chosen one's says what is showing")
            check(onlyToday.segmentHelp(.earlier, chosen: false) == "Nothing from before today"
                  && onlyEarlier.segmentHelp(.today, chosen: false) == "Nothing arrived today",
                  "an empty segment's says why it does nothing")
            check(BriefReady.groupedMeta(.today, meta: "MAIL") == "NEW · MAIL"
                  && BriefReady.groupedMeta(.earlier, meta: "MAIL · 9:14 AM") == "EARLIER · MAIL · 9:14 AM"
                  && BriefReady.groupedMeta(.today, meta: "") == "NEW", "the meta line's leading word")
            // The service starts a fresh item's line with "NEW": never "NEW · NEW", nor "EARLIER · NEW".
            check(BriefReady.groupedMeta(.today, meta: "NEW · MAIL") == "NEW · MAIL"
                  && BriefReady.groupedMeta(.earlier, meta: "NEW · TEXTS") == "EARLIER · TEXTS"
                  && BriefReady.groupedMeta(.today, meta: "NEW") == "NEW" && BriefReady.groupedMeta(.today, meta: "new · Mail") == "NEW · Mail",
                  "the line's own leading NEW gives way to the group's word")
            check(BriefReady.metaAfterGroup("WAITING 1 DAY · MAIL") == "WAITING 1 DAY · MAIL"
                  && BriefReady.metaAfterGroup("MAIL · NEW") == "MAIL · NEW" && BriefReady.metaAfterGroup("NEWSLETTER · MAIL") == "NEWSLETTER · MAIL",
                  "only a leading NEW goes; anything else is kept")
        }
        print("Proactive checks: \(count) passed")
    }
}

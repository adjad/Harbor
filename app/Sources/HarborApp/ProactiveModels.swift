import Foundation

/// What the proactive engine (service/proactive) caught up on before you asked:
/// `GET /assistant/today` → `workspace.proactive`. Ready-to-fire cards, the
/// to-do list built from every source, and one summary per mail thread or text
/// conversation.
///
/// Decoding never throws. A missing, partial or malformed `proactive` object
/// (an older service, a field the engine dropped) leaves defaults in place and
/// skips just the bad rows, so it can never take the rest of the day's plan
/// down with it.
///
/// Pure Foundation, checked by tests/ProactiveChecks.swift without the app.
struct ProactiveState: Decodable, Equatable {
    struct Progress: Decodable, Equatable {
        var done: Int = 0
        var total: Int = 0
    }

    /// "ready", "working" or "unavailable".
    var state: String = "unavailable"
    var asOf: Double? = nil
    var progress: Progress? = nil
    var accounts: [String] = []
    /// The owner's own bucket: this Mac's texts, Notes, Reminders, Calendar
    /// and Mail. Linked Google accounts only ever carry their own mail and calendar.
    var ownerID: String = "me"
    var ownerLabel: String = ""
    /// A 2–3 sentence overview of the day.
    var summary: String = ""
    /// One sentence for the top of the Brief (W1); else the summary's first.
    var lede: String = ""
    /// Why there is nothing yet, when the engine hasn't read anything.
    var reason: String = ""
    /// The sources the service says Harbor couldn't read (cycle.honest).
    var unread: [String] = []
    /// Linked Google accounts whose mail Harbor read recently: connected (not
    /// expired or failing) with a fresh sync (cycle.google_mail_read). Mail
    /// counts as read through them, and only through them.
    var mailReadBy: [String] = []
    /// Connected Google accounts Harbor couldn't check (mail_unread_by): while
    /// any is listed, mail is only partly read and never an all-clear.
    var mailUnreadBy: [String] = []
    /// Why each of those wasn't checked: "reconnect" or "syncing".
    var mailUnreadReasons: [String: String] = [:]
    var uncheckedMail: UncheckedMail { UncheckedMail(unreadBy: mailUnreadBy, reasons: mailUnreadReasons) }
    /// The work behind the cards: what Harbor read, found and drafted.
    var stats: Stats? = nil
    /// Harbor is catching the Brief up after a long absence (a relaunch, the
    /// model coming back after Save memory, the notch opening on an old Brief;
    /// service/proactive/return_refresh.py), so what shows is from before.
    var updating = false
    /// Back after a long gap (a night, a day away), the Brief's sources are
    /// still coming in (service/proactive/brief_warmup.py): what shows is
    /// partial, and no row may give an all-clear yet.
    var building = false
    /// The sources not in yet: "email", "messages", "calendar", "reminders", "day", "drafts".
    var buildingFor: [String] = []
    /// Past the wait's timeout, the sources that still haven't come in.
    var late: [String] = []

    struct Stats: Decodable, Equatable {
        var read: Int = 0
        var found: Int = 0
        var drafted: Int = 0
        var filtered: Int = 0
        var asOf: Double? = nil
        /// What each source left out at its cap ("mail", "texts", "reminders",
        /// "notes", "threads"), so a cut list says so; empty from an older service.
        var cut: [String: Int] = [:]
        /// The newest rows skipped as newsletters (`filtered_rows`, at most 50),
        /// listed read-only so a wrongly skipped mail can be spotted; nil from an
        /// older service, which only counts them.
        var filteredRows: [FilteredRow]? = nil

        /// How many a source left out at its cap; 0 when it cut nothing.
        func cutCount(_ sources: String...) -> Int { sources.reduce(0) { $0 + max(0, cut[$1] ?? 0) } }
    }

    /// One mail or text skipped as bulk: who, what, when. Never acted on.
    struct FilteredRow: Decodable, Equatable, Identifiable {
        var id = ""
        var source = ""
        var sender = ""
        var title = ""
        var ts: Double? = nil

        private enum Keys: String, CodingKey { case id, source, sender, title, ts }

        init(id: String = "", source: String = "", sender: String = "", title: String = "", ts: Double? = nil) {
            self.id = id
            self.source = source
            self.sender = sender
            self.title = title
            self.ts = ts
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: Keys.self)
            id = c.lenientString(.id) ?? ""
            source = c.lenientString(.source) ?? ""
            sender = c.lenientString(.sender) ?? ""
            title = c.lenientString(.title) ?? ""
            ts = c.lenient(.ts, Double.self)
        }
    }
    var cards: [ProactiveCard] = []
    var todos: [ProactiveTodo] = []
    var threads: [ProactiveThread] = []

    var isWorking: Bool { state == "working" }
    var isUnavailable: Bool { state != "ready" && state != "working" }
    /// "Ready" with nothing read and no account is a cycle that never read
    /// anything (no source could be opened), not an all-clear.
    var hasReadNothing: Bool {
        state == "ready" && (stats?.read ?? 0) == 0 && accounts.isEmpty && cards.isEmpty && todos.isEmpty && threads.isEmpty
    }

    // MARK: Honesty about unread sources

    /// The day's sources Harbor couldn't read, from the workspace's coverage
    /// (`source_coverage`), in reading order. Mail follows SourceAccess.mail:
    /// read through a connected Google account (`mailReadBy`) counts, and any
    /// account left unchecked (`mailUnreadBy`) makes mail only partly read.
    func unreadSources(_ coverage: [SourceAccess]) -> [SourceAccess] {
        ["calendar", "reminders", "email", "messages"].compactMap { source in
            guard var access = coverage.first(where: { $0.source == source }) else { return nil }
            if source == "email" { access = SourceAccess.mail(access, readBy: mailReadBy, unchecked: uncheckedMail) }
            return access.readable ? nil : access
        }
    }

    /// The mail-and-texts list's line when it lists nothing: an all-clear only
    /// once both were read; nil otherwise (the unread rows say why).
    static func attentionEmptyLine(unread: [SourceAccess]) -> String? {
        unread.contains { $0.source == "email" || $0.source == "messages" } ? nil
            : "Nothing in your inbox or texts needs you."
    }

    /// The collapsed to-do row, honest about what couldn't be read.
    func todoLine(unread: [SourceAccess]) -> String {
        let open = todos.filter { !$0.done }
        if open.isEmpty && !unread.isEmpty {
            return todos.isEmpty ? "No to-dos in what Harbor could read" : "All to-dos done in what Harbor could read"
        }
        return todoLine
    }

    /// The calendar row's line when nothing is left on today (BriefPlate.calendarLine).
    static func emptyDayLine(calendarUnread: Bool, earlierToday: Int = 0) -> String {
        BriefPlate.calendarLine(upcoming: [], allDay: [], earlierToday: earlierToday, calendarUnread: calendarUnread)
    }

    init(state: String = "ready", asOf: Double? = nil, progress: Progress? = nil, accounts: [String] = [],
         summary: String = "", cards: [ProactiveCard] = [], todos: [ProactiveTodo] = [], threads: [ProactiveThread] = []) {
        self.state = state
        self.asOf = asOf
        self.progress = progress
        self.accounts = accounts
        self.summary = summary
        self.cards = cards
        self.todos = todos
        self.threads = threads
    }

    private enum Keys: String, CodingKey { case state, as_of, progress, accounts, summary, cards, todos, threads, lede, stats, owner, reason, unread, mail_read_by, mail_unread_by, mail_unread_reasons, updating, building, building_for, late }
    private enum OwnerKeys: String, CodingKey { case id, label }
    private enum StatsKeys: String, CodingKey { case read, found, drafted, filtered, as_of, cut, filtered_rows }

    init(from decoder: Decoder) {
        guard let c = try? decoder.container(keyedBy: Keys.self) else { return }
        state = c.lenientString(.state) ?? "unavailable"
        asOf = c.lenient(.as_of, Double.self)
        if let p = try? c.nestedContainer(keyedBy: ProgressKeys.self, forKey: .progress) {
            progress = Progress(done: p.lenient(.done, Int.self) ?? 0, total: p.lenient(.total, Int.self) ?? 0)
        }
        accounts = c.lenient(.accounts, LossyList<String>.self)?.items.filter { !$0.isEmpty } ?? []
        lede = c.lenientString(.lede) ?? ""
        reason = c.lenientString(.reason) ?? ""
        unread = c.lenient(.unread, LossyList<String>.self)?.items.filter { !$0.isEmpty } ?? []
        mailReadBy = c.lenient(.mail_read_by, LossyList<String>.self)?.items.filter { !$0.isEmpty } ?? []
        mailUnreadBy = c.lenient(.mail_unread_by, LossyList<String>.self)?.items.filter { !$0.isEmpty } ?? []
        mailUnreadReasons = c.lenient(.mail_unread_reasons, [String: String].self) ?? [:]
        if let o = try? c.nestedContainer(keyedBy: OwnerKeys.self, forKey: .owner) {
            ownerID = o.lenientString(.id).flatMap { $0.isEmpty ? nil : $0 } ?? "me"
            ownerLabel = o.lenientString(.label) ?? ""
        }
        if let st = try? c.nestedContainer(keyedBy: StatsKeys.self, forKey: .stats) {
            stats = Stats(read: st.lenient(.read, Int.self) ?? 0, found: st.lenient(.found, Int.self) ?? 0,
                          drafted: st.lenient(.drafted, Int.self) ?? 0,
                          filtered: st.lenient(.filtered, Int.self) ?? 0, asOf: st.lenient(.as_of, Double.self))
            if let cut = try? st.nestedContainer(keyedBy: AnyKey.self, forKey: .cut) {
                for key in cut.allKeys { if let n = cut.lenient(key, Int.self), n > 0 { stats?.cut[key.stringValue] = n } }
            }
            stats?.filteredRows = st.lenient(.filtered_rows, LossyList<FilteredRow>.self)?.items
                .filter { !$0.sender.isEmpty || !$0.title.isEmpty }
        }
        summary = c.lenientString(.summary) ?? ""
        updating = c.lenient(.updating, Bool.self) ?? false
        building = c.lenient(.building, Bool.self) ?? false
        buildingFor = c.lenient(.building_for, LossyList<String>.self)?.items.filter { !$0.isEmpty } ?? []
        late = c.lenient(.late, LossyList<String>.self)?.items.filter { !$0.isEmpty } ?? []
        cards = c.lenient(.cards, LossyList<ProactiveCard>.self)?.items.filter { !$0.id.isEmpty } ?? []
        todos = c.lenient(.todos, LossyList<ProactiveTodo>.self)?.items.filter { !$0.id.isEmpty && !$0.title.isEmpty } ?? []
        threads = c.lenient(.threads, LossyList<ProactiveThread>.self)?.items.filter { !$0.id.isEmpty } ?? []
    }

    private enum ProgressKeys: String, CodingKey { case done, total }

    // MARK: Presentation

    /// The Brief's one sentence: the engine's lede, else the summary's first
    /// sentence; nil when it sent neither.
    var headline: String? {
        let lede = lede.trimmingCharacters(in: .whitespacesAndNewlines)
        if !lede.isEmpty { return Self.firstSentence(lede) }
        let summary = summary.trimmingCharacters(in: .whitespacesAndNewlines)
        return summary.isEmpty ? nil : Self.firstSentence(summary)
    }

    /// Up to the first sentence end (". ", "! ", "? ") that isn't inside a
    /// number like "2.5" or a clock like "4:15"; the whole text when there's none.
    static func firstSentence(_ text: String) -> String {
        let chars = Array(text)
        var i = 0
        while i < chars.count - 1 {
            if ".!?".contains(chars[i]), chars[i + 1] == " " {
                // "Dr. Lee", "St. Mary's": a title's period isn't an end.
                let before = String(chars[..<i]).split(separator: " ").last.map { $0.lowercased() } ?? ""
                let abbreviation = chars[i] == "." && ["dr", "mr", "mrs", "ms", "st", "prof", "jr", "sr", "vs", "e.g", "i.e"].contains(before)
                if !abbreviation { return String(chars[...i]) }
            }
            i += 1
        }
        return text
    }

    /// "Harbor read 132 emails and texts · skipped 120 newsletters · found 3 things · drafted 1 reply";
    /// nil without stats or when nothing was read.
    var workLine: String? { workLine(short: false) }

    /// The work line; `short` leaves out what was found, for a row it shares.
    func workLine(short: Bool) -> String? {
        guard let stats, stats.read > 0 else { return nil }
        var parts = ["Harbor read \(stats.read) email\(stats.read == 1 ? "" : "s") and texts"]
        if stats.filtered > 0 { parts.append("skipped \(stats.filtered) newsletter\(stats.filtered == 1 ? "" : "s")") }
        if !short { parts.append("found \(stats.found) thing\(stats.found == 1 ? "" : "s")") }
        if stats.drafted > 0 { parts.append("drafted \(stats.drafted) repl\(stats.drafted == 1 ? "y" : "ies")") }
        return parts.joined(separator: " · ")
    }

    /// The Brief's footer: "Harbor read 49 · skipped 3 · found 3"; the whole
    /// work line is its tooltip. Nil before anything was read.
    var footLine: String? {
        guard let stats, stats.read > 0 else { return nil }
        var parts = ["Harbor read \(stats.read)"]
        if stats.filtered > 0 { parts.append("skipped \(stats.filtered)") }
        parts.append("found \(stats.found)")
        return parts.joined(separator: " · ")
    }

    /// The collapsed to-do row: "4 to-dos · Readings ×2, Worksheet 3". Open
    /// to-dos only; the same title twice is counted once with ×n.
    var todoLine: String {
        let open = todos.filter { !$0.done }
        guard !open.isEmpty else { return todos.isEmpty ? "No to-dos" : "All to-dos done" }
        var order: [String] = []
        var counts: [String: (title: String, n: Int)] = [:]
        for todo in open {
            let key = DayTimeline.todoKey(todo.title)
            if let seen = counts[key] { counts[key] = (seen.title, seen.n + 1) } else {
                order.append(key)
                counts[key] = (todo.title, 1)
            }
        }
        let names = order.compactMap { counts[$0] }.map { $0.n > 1 ? "\($0.title) ×\($0.n)" : $0.title }
        return "\(open.count) to-do\(open.count == 1 ? "" : "s") · " + names.joined(separator: ", ")
    }

    /// The collapsed mail-and-texts row: "Mail and texts · Ed, Mom, Corin, +3",
    /// people waiting on a reply first.
    var peopleLine: String {
        var names: [String] = []
        for thread in orderedThreads {
            let name = thread.who.trimmingCharacters(in: .whitespaces)
            if !name.isEmpty && !names.contains(name) { names.append(name) }
        }
        guard !names.isEmpty else { return "Mail and texts · nothing new" }
        let shown = names.prefix(3).joined(separator: ", ")
        return "Mail and texts · " + shown + (names.count > 3 ? ", +\(names.count - 3)" : "")
    }

    /// "Reading 12 of 40…" while the engine works.
    var progressLabel: String {
        guard let progress, progress.total > 0 else { return "Reading your mail and texts…" }
        return "Reading \(min(progress.done, progress.total)) of \(progress.total)…"
    }

    /// 0…1 for a progress bar, or nil when the engine hasn't said how far.
    var progressFraction: Double? {
        guard let progress, progress.total > 0 else { return nil }
        return min(1, max(0, Double(progress.done) / Double(progress.total)))
    }

    /// Whether an item tagged `account` belongs to the chosen account. No choice
    /// shows everything; an untagged item (this Mac's Messages, Reminders,
    /// Notes) belongs to the owner's own bucket.
    func belongs(_ account: String, to chosen: String?) -> Bool {
        guard let chosen else { return true }
        let owner = account.isEmpty ? ownerID : account
        return owner.caseInsensitiveCompare(chosen) == .orderedSame
    }

    /// The same state with only the chosen account's cards, to-dos and threads.
    func only(_ chosen: String?) -> ProactiveState {
        guard chosen != nil else { return self }
        var copy = self
        copy.cards = cards.filter { belongs($0.account, to: chosen) }
        copy.todos = todos.filter { belongs($0.account, to: chosen) }
        copy.threads = threads.filter { belongs($0.account, to: chosen) }
        return copy
    }

    /// To-dos in the order to do them: open first, soonest due first, undated
    /// last; done ones keep their place at the bottom.
    var orderedTodos: [ProactiveTodo] {
        todos.enumerated().sorted { a, b in
            if a.element.done != b.element.done { return !a.element.done }
            let x = a.element.dueTs ?? .infinity, y = b.element.dueTs ?? .infinity
            return x != y ? x < y : a.offset < b.offset
        }.map(\.element)
    }

    /// Threads in the order they need you: a reply first, then people before
    /// organizations, then newest first.
    var orderedThreads: [ProactiveThread] {
        threads.enumerated().sorted { a, b in
            if a.element.needsReply != b.element.needsReply { return a.element.needsReply }
            if a.element.isOrganization != b.element.isOrganization { return !a.element.isOrganization }
            let x = a.element.receivedTs ?? 0, y = b.element.receivedTs ?? 0
            return x != y ? x > y : a.offset < b.offset
        }.map(\.element)
    }

    /// A short chip name for an account: the part before the @, unless two
    /// accounts share it.
    func chipName(_ account: String) -> String {
        if account == ownerID { return ownerLabel.isEmpty ? "You" : ownerLabel }
        let local = account.split(separator: "@").first.map(String.init) ?? account
        let clashes = accounts.filter { ($0.split(separator: "@").first.map(String.init) ?? $0) == local }.count > 1
        return clashes || local.isEmpty ? account : local
    }
}

/// One ready-to-fire card: "Before you ask".
struct ProactiveCard: Decodable, Equatable, Identifiable {
    struct Source: Decodable, Equatable {
        var kind = "", ref = "", who = "", quote = ""
        private enum Keys: String, CodingKey { case kind, ref, who, quote }
        init(kind: String = "", ref: String = "", who: String = "", quote: String = "") {
            self.kind = kind; self.ref = ref; self.who = who; self.quote = quote
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: Keys.self)
            kind = c.lenientString(.kind) ?? ""
            ref = c.lenientString(.ref) ?? ""
            who = c.lenientString(.who) ?? ""
            quote = c.lenientString(.quote) ?? ""
        }
    }

    struct Action: Decodable, Equatable {
        /// "email_reply", "text_reply", "reminder", "calendar_event", "add_to_day", "block_time", "read",
        /// or "undo_add": a "Harbor did this" card (meta "ADDED · CALENDAR"), whose button removes exactly
        /// what Harbor added (service/proactive/autoadd.py). It fires through the same card route.
        var method = ""
        /// The one question-style button: "Reply & add to calendar?".
        var button = ""
        /// The verbatim draft the person can read and edit before firing.
        var draft = ""
        var recipient = ""
        /// For "block_time": the hour Harbor would hold.
        var slot: Slot? = nil
        /// "unknown" while the service holds the card locked (store.locked): a send of
        /// it, or of another reply in its conversation within the hour, wasn't
        /// confirmed. "not_delivered" once Messages marked a text from it Not Delivered.
        /// The lock outlives a relaunch, and the service refuses a second send.
        var locked = ""
        struct Slot: Decodable, Equatable { var start: Double; var end: Double }
        private enum Keys: String, CodingKey { case method, button, draft, recipient, slot, locked }
        private enum SlotKeys: String, CodingKey { case start, end }
        init(method: String = "", button: String = "", draft: String = "", recipient: String = "", slot: Slot? = nil,
             locked: String = "") {
            self.method = method; self.button = button; self.draft = draft; self.recipient = recipient; self.slot = slot
            self.locked = locked
        }
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: Keys.self)
            method = c.lenientString(.method) ?? ""
            button = c.lenientString(.button) ?? ""
            draft = c.lenientString(.draft) ?? ""
            recipient = c.lenientString(.recipient) ?? ""
            locked = c.lenientString(.locked) ?? ""
            if let sc = try? c.nestedContainer(keyedBy: SlotKeys.self, forKey: .slot),
               let start = sc.lenient(.start, Double.self), let end = sc.lenient(.end, Double.self), end > start {
                slot = Slot(start: start, end: end)
            }
        }

        /// The button's words, never empty.
        var label: String {
            let trimmed = button.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty { return trimmed }
            switch method {
            case "email_reply", "text_reply": return "Send the reply?"
            case "reminder": return "Add the reminder?"
            case "calendar_event": return "Add to calendar?"
            case "add_to_day": return "Add to my day?"
            case "block_time": return "Block the time?"
            case "undo_add": return "Undo?"
            default: return "Got it"
            }
        }

        /// A done card's button undoes something that already happened, so it is not a question.
        var undoLabel: String { "Undo" }

        /// Whether the draft is something the person sends, so it opens editable.
        var sendsDraft: Bool { method == "email_reply" || method == "text_reply" }

        /// A reply the service holds locked: it may already have gone out, so the
        /// card offers no Send and says where to check, as after a send this
        /// session couldn't confirm.
        var isUnconfirmed: Bool { sendsDraft && (locked == "unknown" || locked == "not_delivered") }

        /// What such a card says (ProactiveOutcome.unconfirmedLine, or the Not
        /// Delivered line for a text Messages marked so); nil for any other.
        var lockedLine: String? {
            guard isUnconfirmed else { return nil }
            return locked == "not_delivered" ? ProactiveOutcome.notDeliveredLine
                : ProactiveOutcome.unconfirmedLine(method: method)
        }

        /// How long the app waits for the service to answer a fire. A reply is
        /// two round trips to Mail, each allowed 45 seconds, so it gets the
        /// room the Brief's reply composer gives its own send.
        var fireTimeout: TimeInterval { sendsDraft ? 120 : 60 }

        /// What the card's main button does now. A reply never sends a draft the
        /// person hasn't seen: its first tap opens the draft, and Send sits
        /// inside the shown draft.
        enum Step: Equatable { case openDraft, fire }
        func primaryStep(draftOpen: Bool) -> Step { sendsDraft && !draftOpen ? .openDraft : .fire }

        /// The main button's words for that step: the card's question until the
        /// draft is open, then "Send".
        func primaryLabel(draftOpen: Bool) -> String {
            guard sendsDraft else { return label }
            return draftOpen ? "Send" : label
        }
    }

    var id = ""
    /// The caps line: "OVERDUE · 3 DAYS · MAIL".
    var meta = ""
    var title = ""
    /// What Harbor did: "I checked… I've drafted…".
    var body = ""
    var why = ""
    var account = ""
    var sources: [Source] = []
    var action: Action? = nil
    /// For a mail card: the thread's `{message_id, account, account_id}`, when the engine sent one.
    var replyRef: [String: String] = [:]
    /// A grouped "Harbor did this" card (service/proactive/autoadd.py group_done): everything Harbor did
    /// today, or earlier, as one card. Each member is that thing's own card, and its Undo fires it.
    var members: [ProactiveCard] = []
    /// Lines for writes Harbor could not confirm ("May have added …: check Calendar"). No Undo.
    var notes: [String] = []
    /// The day and time a done card is for ("Fri, Nov 13 at 7 PM"), shown on its row in a group.
    var when = ""
    /// For a reply: what it answers, one line built by the engine from the message itself
    /// ("Community meeting — “Can you come Thursday at 5?”"). Empty from an older service.
    var context = ""
    /// When the email or text the card was made from arrived (`received_ts`), so
    /// Ready can put it in Today or Earlier when its thread isn't listed. Nil
    /// from an older service or for a card made from no message.
    var receivedTs: Double? = nil

    static let groupMethod = "harbor_did"
    static let groupRows = 4
    var isGroup: Bool { action?.method == Self.groupMethod }

    private enum Keys: String, CodingKey {
        case id, meta, title, body, why, account, sources, action, reply_ref, members, notes, when, context, received_ts
    }

    init(id: String, meta: String = "", title: String = "", body: String = "", why: String = "",
         account: String = "", sources: [Source] = [], action: Action? = nil) {
        self.id = id; self.meta = meta; self.title = title; self.body = body; self.why = why
        self.account = account; self.sources = sources; self.action = action
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        id = c.lenientString(.id) ?? ""
        meta = c.lenientString(.meta) ?? ""
        title = c.lenientString(.title) ?? ""
        body = c.lenientString(.body) ?? ""
        why = c.lenientString(.why) ?? ""
        account = c.lenientString(.account) ?? ""
        sources = c.lenient(.sources, LossyList<Source>.self)?.items ?? []
        action = c.lenient(.action, Action.self)
        replyRef = c.lenientRef(.reply_ref)
        members = c.lenient(.members, LossyList<ProactiveCard>.self)?.items ?? []
        notes = (c.lenient(.notes, LossyList<String>.self)?.items ?? []).filter { !$0.isEmpty }
        when = c.lenientString(.when) ?? ""
        context = c.lenientString(.context) ?? ""
        receivedTs = c.lenient(.received_ts, Double.self).flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
    }

    /// The card's name on a chip under the one shown.
    var chipTitle: String { title.isEmpty ? metaLine.capitalized : title }

    /// The meta line, uppercased; built from the first source when the engine sent none.
    /// A "Harbor did this" card: Harbor already added the event or reminder, and the button undoes it.
    var harborDidThis: Bool { action?.method == "undo_add" || isGroup }

    /// The meta line of a "Harbor did this" card says who acted: "HARBOR DID THIS · CALENDAR".
    static func didThisLine(_ meta: String) -> String {
        // "ADDED · CALENDAR" names the place after the dot; a plain "REMINDER" is the place itself.
        let parts = meta.split(separator: "·").map { $0.trimmingCharacters(in: .whitespacesAndNewlines).uppercased() }
        let place = parts.count > 1 ? parts.dropFirst().joined(separator: " · ") : (parts.first ?? "")
        return place.isEmpty || place == "DONE" ? "HARBOR DID THIS" : "HARBOR DID THIS · " + place
    }

    var metaLine: String {
        if harborDidThis { return Self.didThisLine(meta) }
        let trimmed = meta.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmed.isEmpty { return trimmed.uppercased() }
        let kind = sources.first.map { DayTimeline.sourceName($0.kind) } ?? ""
        return kind.isEmpty ? "BEFORE YOU ASK" : kind.uppercased()
    }
}

/// One to-do, from any source.
struct ProactiveTodo: Decodable, Equatable, Identifiable {
    var id = ""
    var title = ""
    /// "mail", "messages", "calendar", "reminders" or "notes".
    var source = ""
    var account = ""
    var who = ""
    var quote = ""
    var dueTs: Double? = nil
    var dueLabel = ""
    var kind = ""
    var done = false
    var cardID: String? = nil
    /// What Clear sends back (cycle.item_fingerprint); empty from an older service.
    var fingerprint = ""
    /// The email or conversation it was made from: its thread's id is "thread:" + ref,
    /// its card's source carries it. Empty from an older service and for rule-made to-dos.
    var ref = ""
    /// A dated reminder Mark done can complete in Reminders.
    var canComplete = false
    /// The ask it is about now (the conversation and its latest incoming message):
    /// someone writing again keeps the id and changes this (BriefTodoMark). Empty
    /// for a rule-made to-do and from an older service.
    var ask = ""
    /// The service added it to Day for the ask it is about now (cycle.snapshot's
    /// added_to_day): kept across a relaunch, unlike the Brief's own marks.
    var addedToDay = false
    /// Set for a row the Brief took from Day (DayTimeline.briefTasks), which the
    /// engine never sent: a planner task its check completes (TodayModel.edit),
    /// or a Needs you reminder its Mark done completes. Never decoded.
    var planTaskID: String? = nil
    var needID: String? = nil

    private enum Keys: String, CodingKey {
        case id, title, source, account, who, quote, due_ts, due_label, kind, done, card_id, fingerprint, ref, can_complete, ask
        case added_to_day
    }

    init(id: String, title: String, source: String, account: String = "", who: String = "", quote: String = "",
         dueTs: Double? = nil, dueLabel: String = "", kind: String = "", done: Bool = false, cardID: String? = nil) {
        self.id = id; self.title = title; self.source = source; self.account = account; self.who = who
        self.quote = quote; self.dueTs = dueTs; self.dueLabel = dueLabel; self.kind = kind; self.done = done
        self.cardID = cardID
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        id = c.lenientString(.id) ?? ""
        title = c.lenientString(.title) ?? ""
        source = c.lenientString(.source) ?? ""
        account = c.lenientString(.account) ?? ""
        who = c.lenientString(.who) ?? ""
        quote = c.lenientString(.quote) ?? ""
        dueTs = c.lenient(.due_ts, Double.self).flatMap { $0.isFinite ? $0 : nil }
        dueLabel = c.lenientString(.due_label) ?? ""
        kind = c.lenientString(.kind) ?? ""
        done = c.lenient(.done, Bool.self) ?? false
        cardID = c.lenientString(.card_id).flatMap { $0.isEmpty ? nil : $0 }
        fingerprint = c.lenientString(.fingerprint) ?? ""
        ref = c.lenientString(.ref) ?? ""
        canComplete = c.lenient(.can_complete, Bool.self) ?? false
        ask = c.lenientString(.ask) ?? ""
        addedToDay = c.lenient(.added_to_day, Bool.self) ?? false
    }

    /// Its trailing × (NeedsYouActionsModel): Clear for every to-do, Mark done
    /// only for an open dated reminder. A Day reminder answers on the Needs you
    /// route (the one Day's own Done uses) under its own id.
    var actionRow: NeedsYouRow {
        NeedsYouRow(id: needID ?? id, label: nil, text: title, overdue: false,
                    fingerprint: fingerprint.isEmpty ? nil : fingerprint,
                    canComplete: canComplete && !done && source == "reminders",
                    route: needID == nil ? NeedsYouRow.todoRoute : NeedsYouRow.needsYouRoute)
    }

    /// A row for what Day holds that the to-do list doesn't (DayTimeline.briefTasks).
    /// `fingerprint` and `canComplete` come from the workspace's Needs you item
    /// of the same id, when it lists one.
    init(day task: DayTimeline.BriefTask, fingerprint: String = "", canComplete: Bool = false) {
        self.init(id: task.id, title: task.title, source: task.needID == nil ? "harbor" : "reminders",
                  dueTs: task.due, dueLabel: task.dueLabel, kind: task.needID == nil ? "task" : "")
        who = task.note
        planTaskID = task.taskID
        needID = task.needID
        self.fingerprint = fingerprint
        self.canComplete = canComplete
    }

    /// Who it is from as a row shows it ("Sam in a group of 3 (…)", not
    /// "Sam in of 3 (…)"); `who` stays as the service sent it (BriefPlate.who).
    var shownWho: String { BriefPlate.who(who) }

    /// As the Day tab's timeline takes it.
    var dayInput: DayTodoInput {
        DayTodoInput(id: id, title: title, source: source, who: shownWho, due: dueTs, dueLabel: dueLabel, kind: kind, done: done)
    }

    /// A calendar event is already on the Day, and a row taken from Day is on it; anything else can be added to it.
    var canAddToDay: Bool { source != "calendar" && planTaskID == nil && needID == nil }
}

/// A check-off or Add to Day made on this Mac, shown ahead of the next plan. A
/// to-do is named by its conversation, so the mark holds for the ask it was made
/// on, as the service's own done mark does: someone writing again is a new ask,
/// and the plan's word stands for it. A mark or a to-do with no ask holds by id.
struct BriefTodoMark: Equatable {
    /// Checked off (or added to Day), or not.
    var value: Bool
    /// The to-do's ask when it was marked (ProactiveTodo.ask).
    var ask: String

    init(_ value: Bool, for todo: ProactiveTodo?) {
        self.value = value
        ask = todo?.ask ?? ""
    }

    /// Whether the mark is about the to-do as the plan lists it now.
    func holds(for todo: ProactiveTodo) -> Bool { ask.isEmpty || todo.ask.isEmpty || ask == todo.ask }

    /// A to-do's state: its mark while that holds, else what the plan says.
    static func state(_ mark: BriefTodoMark?, of todo: ProactiveTodo, plan: Bool) -> Bool {
        guard let mark, mark.holds(for: todo) else { return plan }
        return mark.value
    }

    /// The ids marked on whose mark holds for the plan's to-do of that id; an id
    /// the plan doesn't list keeps its mark.
    static func held(_ marks: [String: BriefTodoMark], listed: [ProactiveTodo]) -> Set<String> {
        var out: Set<String> = []
        for (id, mark) in marks where mark.value {
            if let todo = listed.first(where: { $0.id == id }), !mark.holds(for: todo) { continue }
            out.insert(id)
        }
        return out
    }
}

/// A card fired from the Brief, kept on it after the service drops it. A fired
/// card leaves the service's store at once and the next read of the plan no
/// longer lists it, while the card still asks its one question (ActForConsent)
/// or says its calendar hold failed. Kept, it stays in its place until let go.
struct BriefKeptCard: Equatable {
    var card: ProactiveCard
    /// The ids listed before it when it was fired.
    var before: [String]

    init(card: ProactiveCard, listed: [String]) {
        self.card = card
        before = Array(listed.prefix(while: { $0 != card.id }))
    }

    /// The plan's cards with each kept card the plan no longer lists, and that
    /// belongs to the chosen account, back after the last card listed before it
    /// (else first).
    static func merged(_ cards: [ProactiveCard], kept: [BriefKeptCard], belongs: (ProactiveCard) -> Bool) -> [ProactiveCard] {
        var out = cards
        let ordered = kept.sorted { ($0.before.count, $0.card.id) < ($1.before.count, $1.card.id) }
        for held in ordered where belongs(held.card) && !out.contains(where: { $0.id == held.card.id }) {
            let at = out.lastIndex(where: { held.before.contains($0.id) }).map { $0 + 1 } ?? 0
            out.insert(held.card, at: at)
        }
        return out
    }
}

/// One mail thread or text conversation, summarized.
struct ProactiveThread: Decodable, Equatable, Identifiable {
    var id = ""
    /// "mail" or "messages".
    var source = ""
    var account = ""
    var who = ""
    var title = ""
    var summary = ""
    var needsReply = false
    var receivedTs: Double? = nil
    /// What the reply composer (BriefReplyComposer) drafts from:
    /// `{message_id, account, account_id}`, each optional.
    var replyRef: [String: String] = [:]
    /// What Clear sends back (cycle.item_fingerprint); empty from an older service.
    var fingerprint = ""
    /// When a deadline the email names is due (the service's "deadline" attention);
    /// nil for none and from an older service.
    var deadlineTs: Double? = nil
    /// The service's one-sentence gist for the Emails board's row (no sender
    /// in it); nil when it sent none, a blank one or not a string.
    var gist: String? = nil

    private enum Keys: String, CodingKey {
        case id, source, account, who, title, summary, needs_reply, received_ts, reply_ref, fingerprint, deadline_ts, gist
    }

    init(id: String, source: String, account: String = "", who: String = "", title: String = "", summary: String = "",
         needsReply: Bool = false, receivedTs: Double? = nil, replyRef: [String: String] = [:], gist: String? = nil) {
        self.id = id; self.source = source; self.account = account; self.who = who; self.title = title
        self.summary = summary; self.needsReply = needsReply; self.receivedTs = receivedTs; self.replyRef = replyRef
        self.gist = ProactiveThread.cleanGist(gist)
    }

    /// Trimmed; nil for none or blank.
    static func cleanGist(_ raw: String?) -> String? {
        let text = (raw ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : text
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: Keys.self)
        id = c.lenientString(.id) ?? ""
        source = c.lenientString(.source) ?? ""
        account = c.lenientString(.account) ?? ""
        who = c.lenientString(.who) ?? ""
        title = c.lenientString(.title) ?? ""
        summary = c.lenientString(.summary) ?? ""
        needsReply = c.lenient(.needs_reply, Bool.self) ?? false
        receivedTs = c.lenient(.received_ts, Double.self).flatMap { $0.isFinite ? $0 : nil }
        replyRef = c.lenientRef(.reply_ref)
        fingerprint = c.lenientString(.fingerprint) ?? ""
        deadlineTs = c.lenient(.deadline_ts, Double.self).flatMap { $0.isFinite ? $0 : nil }
        gist = Self.cleanGist(c.lenient(.gist, String.self))
    }

    /// Who it is from as a row shows it (BriefPlate.who); `who` stays as sent.
    var shownWho: String { BriefPlate.who(who) }

    /// Its trailing ×: Clear only. Nothing is marked read or answered.
    var actionRow: NeedsYouRow {
        NeedsYouRow(id: id, label: nil, text: who.isEmpty ? title : who + ": " + title, overdue: false,
                    fingerprint: fingerprint.isEmpty ? nil : fingerprint, route: NeedsYouRow.threadRoute)
    }

    /// From a team, company or mailer rather than a person, by its name.
    var isOrganization: Bool {
        let name = who.lowercased()
        guard !name.isEmpty else { return false }
        let words = ["team", "inc", "llc", "noreply", "no-reply", "support", "newsletter", "news", "notification",
                     "events", "office", "admissions", "department", "university", "store", "billing", "digest", "updates"]
        return words.contains { name.contains($0) }
    }

    /// Mail threads with a reference can be answered from the Brief.
    var canReply: Bool { (source == "mail" || source == "email") && !(replyRef["message_id"] ?? "").isEmpty }
    /// The account the reply goes out from: the reference's, else the thread's.
    var replyAccount: String { replyRef["account"].flatMap { $0.isEmpty ? nil : $0 } ?? account }
    /// A plain reference for Ask: the message id.
    var reference: String { replyRef["message_id"] ?? "" }
    /// The line shown collapsed: the summary, else the subject.
    var line: String { summary.isEmpty ? title : summary }
}

/// What the service said about a fire, dismiss or to-do change.
struct ProactiveOutcome: Equatable {
    var ok: Bool
    var message: String
    /// "open_in_calendar", "open_in_gmail", … when the engine handed the step back.
    var handoff: String = ""
    var url: String = ""
    /// The service's word for how a fire ended ("sent", "confirm", "refused",
    /// "unknown", "locked", "blocked", …); empty when it sent none.
    var status: String = ""
    /// A reply that also promised a calendar hold went out, but the hold wasn't
    /// added (the service's `event.ok` is false). The send stands, so `ok` does too.
    var eventFailed: Bool = false

    /// What a card says once its fire went through: the service's sentence,
    /// else "Opened to finish" for a step handed back, else "Done". A reply
    /// whose calendar hold wasn't added says so instead, never "Done".
    func doneLine(handedBack: Bool) -> String {
        if eventFailed { return Self.holdFailedLine }
        if !message.isEmpty { return message }
        return handedBack ? "Opened to finish" : "Done"
    }

    static let holdFailedLine = "Sent, but not added to your calendar"

    /// Whether a card's done line is a warning rather than a success: the reply
    /// went out but its calendar hold didn't. Drawn with the attention mark.
    static func doneWarns(_ line: String) -> Bool { line == holdFailedLine }

    /// A 2xx reply is a success unless it says `ok: false` (or names an error).
    static func parse(_ data: Data) -> ProactiveOutcome {
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        let error = (obj["error"] as? String) ?? ""
        let ok = (obj["ok"] as? Bool) ?? error.isEmpty
        var message = [obj["detail"], obj["message"], obj["error"]].compactMap { $0 as? String }.first { !$0.isEmpty } ?? ""
        let handoff = [obj["result"], obj["handoff"]].compactMap { $0 as? String }.first { $0.hasPrefix("open_") } ?? ""
        let url = [obj["open_url"], obj["url"]].compactMap { $0 as? String }.first { !$0.isEmpty } ?? ""
        if !ok, !isSentence(message) {
            // A reply that wasn't sent names a code in `error` ("recipients_changed",
            // "unconfirmed") and says it in `result`. A card never shows the code.
            let said = (obj["result"] as? String) ?? ""
            message = isSentence(said) && !said.hasPrefix("open_") ? said : ""
        }
        let eventFailed = ((obj["event"] as? [String: Any])?["ok"] as? Bool) == false
        return ProactiveOutcome(ok: ok, message: message, handoff: handoff, url: url,
                                status: (obj["status"] as? String) ?? "", eventFailed: eventFailed)
    }

    /// Words for a person, not a code like "recipients_changed" or "KeyError".
    private static func isSentence(_ text: String) -> Bool { text.contains { $0 == " " } }

    /// What a card does with a fire the service did not report as done.
    enum Refusal: Equatable {
        /// Nothing happened. The reason, and the button to try again.
        case retry(String)
        /// Nothing was sent: Mail reported other recipients than the card
        /// showed. The card shows them, and Send waits for a fresh tap.
        case confirm(String)
        /// A reply that may have gone out. The same send is never offered again.
        case unconfirmed(String)
    }

    /// How a card takes this outcome when it isn't `ok`. `method` is the
    /// card's own ("email_reply", "text_reply", "reminder", …): only a reply
    /// can be waiting for a confirm, or be out with no answer.
    func refusal(method: String) -> Refusal {
        let reply = method == "email_reply" || method == "text_reply"
        if reply, status == "confirm" {
            return .confirm(message.isEmpty ? "The recipients changed. Check them, then tap Send to confirm." : message)
        }
        if reply, status == "unknown" || status == "locked" || status == "not_delivered" {
            let fallback = status == "not_delivered" ? Self.notDeliveredLine : Self.unconfirmedLine(method: method)
            return .unconfirmed(message.isEmpty ? fallback : message)
        }
        return .retry(message.isEmpty ? "That didn't go through. Try again." : message)
    }

    /// What a text card says once Messages shows the send as Not Delivered
    /// (the service never sends the same one again from the card).
    static let notDeliveredLine = "Messages shows it as Not Delivered. Check Messages before trying again."

    /// What a reply card says when nothing answered whether it was sent.
    static func unconfirmedLine(method: String) -> String {
        method == "text_reply" ? "Harbor couldn't confirm the text. Check Messages before trying again."
            : "Harbor couldn't confirm the reply. Check Mail before trying again."
    }

    /// Whether a fire's thrown error proves the request never reached the
    /// service (nothing was listening, or there was no address to ask), so
    /// nothing can have been sent. A timeout or a dropped connection proves
    /// nothing: the service may still be sending.
    static func neverReached(_ error: Error) -> Bool {
        guard let code = (error as? URLError)?.code else { return false }
        return code == .cannotConnectToHost || code == .cannotFindHost || code == .badURL
    }
}

// MARK: - Lenient decoding

/// An array that keeps the rows that decode and skips the rest.
struct LossyList<T: Decodable>: Decodable {
    var items: [T] = []
    private struct Skip: Decodable { init(from decoder: Decoder) throws {} }
    init(from decoder: Decoder) throws {
        var c = try decoder.unkeyedContainer()
        while !c.isAtEnd {
            if let item = try? c.decode(T.self) { items.append(item) }
            else if (try? c.decode(Skip.self)) == nil { break }
        }
    }
}

extension KeyedDecodingContainer {
    /// The value, or nil when it is missing, null or the wrong type.
    func lenient<T: Decodable>(_ key: Key, _ type: T.Type) -> T? {
        (try? decodeIfPresent(type, forKey: key)) ?? nil
    }

    /// A `{message_id, account, account_id}` reference: the string values of an
    /// object, or a bare string taken as the message id; empty otherwise.
    func lenientRef(_ key: Key) -> [String: String] {
        if let s = lenient(key, String.self) { return s.isEmpty ? [:] : ["message_id": s] }
        guard let nested = try? nestedContainer(keyedBy: AnyKey.self, forKey: key) else { return [:] }
        var out: [String: String] = [:]
        for k in nested.allKeys { if let v = nested.lenientString(k) { out[k.stringValue] = v } }
        return out
    }

    /// A string, or a number written as one; nil otherwise.
    func lenientString(_ key: Key) -> String? {
        if let s = lenient(key, String.self) { return s }
        if let i = lenient(key, Int.self) { return String(i) }
        return nil
    }
}

/// Any key, for reading an object whose keys aren't fixed.
struct AnyKey: CodingKey {
    var stringValue: String
    var intValue: Int? { nil }
    init?(stringValue: String) { self.stringValue = stringValue }
    init?(intValue: Int) { return nil }
}

/// One row of the Brief's "On your plate" list: a to-do or school work (R6).
enum PlateItem: Identifiable, Equatable {
    case todo(ProactiveTodo)
    case school(StudyDaySummary.Due)

    var id: String {
        switch self {
        case .todo(let todo): return "todo:" + todo.id
        case .school(let due): return "school:" + (due.id.isEmpty ? due.title : due.id)
        }
    }

    var isSchool: Bool {
        if case .school = self { return true }
        return false
    }
}

extension ProactiveState {
    /// School work and to-dos as one list, most urgent first (BriefPlate.order).
    /// `named`: the events the calendar line above the list names; a to-do
    /// that only restates one of them is left out (BriefPlate.restatesCalendar).
    static func plate(todos: [ProactiveTodo], school: [StudyDaySummary.Due], isDone: (ProactiveTodo) -> Bool,
                      now: Double, dayStart: Double, todayEnd: Double, tomorrowEnd: Double,
                      named: [String] = []) -> [PlateItem] {
        var items: [String: PlateItem] = [:]
        var entries: [BriefPlate.Entry] = []
        for todo in todos where !restatesCalendar(todo, named: named) {
            let item = PlateItem.todo(todo)
            items[item.id] = item
            entries.append(BriefPlate.Entry(key: item.id, title: todo.title, due: todo.dueTs,
                                            overdue: todo.dueLabel.lowercased().contains("overdue"), done: isDone(todo)))
        }
        for due in school where items[PlateItem.school(due).id] == nil {
            let item = PlateItem.school(due)
            items[item.id] = item
            entries.append(BriefPlate.Entry(key: item.id, title: due.title, due: due.dueTS, allDay: due.allDay))
        }
        let ordered = BriefPlate.order(entries, now: now, dayStart: dayStart, todayEnd: todayEnd, tomorrowEnd: tomorrowEnd)
        return ordered.compactMap { items[$0.key] }
    }

    /// Whether a to-do only restates an event the calendar line already names:
    /// a calendar event, by its title (case and punctuation aside). It is left
    /// out of the list, so nothing shows twice in ON YOUR PLATE; an event the
    /// line doesn't name (tomorrow's, a fourth one today) stays.
    static func restatesCalendar(_ todo: ProactiveTodo, named: [String]) -> Bool {
        guard todo.kind == "event" || todo.source == "calendar" else { return false }
        let key = BriefPlate.words(todo.title)
        return !key.isEmpty && named.contains { BriefPlate.words($0) == key }
    }

    /// Mail and texts without the ones a reply card already holds: a thread
    /// is the card's when the card sends a drafted reply and names that thread
    /// (its source ref is the thread's item, or its reply reference is the
    /// thread's message). Everything else stays.
    static func threads(_ threads: [ProactiveThread], coveredBy cards: [ProactiveCard]) -> [ProactiveThread] {
        var refs = Set<String>()
        var messages = Set<String>()
        for card in cards where card.action?.sendsDraft == true {
            for source in card.sources where !source.ref.isEmpty { refs.insert(source.ref) }
            if let message = card.replyRef["message_id"], !message.isEmpty { messages.insert(message) }
        }
        guard !refs.isEmpty || !messages.isEmpty else { return threads }
        return threads.filter { thread in
            let item = thread.id.hasPrefix("thread:") ? String(thread.id.dropFirst("thread:".count)) : thread.id
            if refs.contains(item) || refs.contains(thread.id) { return false }
            let message = thread.replyRef["message_id"] ?? ""
            return message.isEmpty || !messages.contains(message)
        }
    }
}


/// A thread answered from the Brief (ProactiveActions.repliedThreads) leaves
/// the list once its reply is closed: while the reply is open its row stays,
/// showing "Sent ✓". Only a send the service verified marks it.
enum BriefReplied {
    /// What a reply answered: the thread and its latest message. A text
    /// conversation keeps its id, so a new message from the same person (a
    /// later received_ts) is a new key and shows again.
    static func key(id: String, receivedTs: Double?) -> String {
        id + "|" + (receivedTs.map { String($0) } ?? "")
    }

    static func listed(id: String, receivedTs: Double?, replied: Set<String>, replying: String?) -> Bool {
        !replied.contains(key(id: id, receivedTs: receivedTs)) || replying == id
    }

    /// The replied keys still worth keeping: those the Brief lists now
    /// (`answered`), or, without that, those whose thread is still listed.
    static func kept(_ replied: Set<String>, listed: Set<String>, answered: Set<String>?) -> Set<String> {
        if let answered { return replied.intersection(answered) }
        return replied.filter { key in
            guard let bar = key.lastIndex(of: "|") else { return listed.contains(key) }
            return listed.contains(String(key[..<bar]))
        }
    }
}

/// The rest of today's calendar as the Brief's section is given it, and
/// whether two lists read the same: every field, so a moved end time redraws
/// the section without waiting on the next minute or plan load. Day blocks
/// carry no location, so there is none to compare.
enum BriefEvents {
    typealias Row = (start: Double, end: Double?, title: String)
    static func same(_ a: [Row], _ b: [Row]) -> Bool {
        a.count == b.count && zip(a, b).allSatisfy { $0.start == $1.start && $0.end == $1.end && $0.title == $1.title }
    }
}

/// The Brief's last plan for today, kept so opening the Brief never waits on a
/// fetch to show what it showed a moment ago: Day may be on another day (the
/// Brief pins back to today and reads it again), and until that read lands the
/// plan held for today's key is shown. Never after a failed read (a refused or
/// unreadable plan must not leave stale rows looking actionable), and never for
/// another day or time zone. Generic so the pure checks compile it alone.
enum BriefHold {
    static func key(day: String, zone: String) -> String { day + "|" + zone }

    /// What the Brief shows: the current plan, else the held one for this key.
    static func pick<Plan>(current: Plan?, held: (key: String, plan: Plan)?, key: String, failed: Bool) -> Plan? {
        if let current { return current }
        guard !failed, let held, held.key == key else { return nil }
        return held.plan
    }
}

/// The Brief while it is still building after a long gap, and after its wait
/// timed out (service/proactive/brief_warmup.py). Pure, for the checks.
enum BriefBuilding {
    /// One cycle, one status: Analyze now runs this same cycle, so no Analyze
    /// now control shows beside it (BriefReady.showsAnalyze).
    static let label = "Building your Brief…"
    /// A zone or list with nothing in it yet: never "nothing needs you".
    static let emptyLine = "Still building · this fills in as your sources come in."

    /// Each source's name, in the order given; Day is left out beside Calendar
    /// or Reminders (it plans from them), and unknown ids are dropped.
    static func names(_ ids: [String]) -> [String] {
        let labels: [String: String] = ["email": "Mail", "messages": "Messages", "calendar": "Calendar",
                                        "reminders": "Reminders", "day": "Day", "drafts": "Drafts"]
        let planned = ids.contains("calendar") || ids.contains("reminders")
        var seen = Set<String>()
        return ids.compactMap { id in
            guard let name = labels[id], !(id == "day" && planned), seen.insert(id).inserted else { return nil }
            return name
        }
    }

    static func joined(_ names: [String]) -> String {
        switch names.count {
        case 0: return ""
        case 1: return names[0]
        case 2: return names[0] + " and " + names[1]
        default: return names.dropLast().joined(separator: ", ") + " and " + names[names.count - 1]
        }
    }

    /// The row's tooltip while building: "Waiting for Mail and Messages".
    static func waitingLine(_ ids: [String]) -> String? {
        let names = names(ids)
        return names.isEmpty ? nil : "Waiting for " + joined(names)
    }

    /// Calendar isn't in: still waited for, or late (silent, or missing after
    /// the timeout). The calendar line then never says the day is empty.
    static func calendarPending(building: Bool, buildingFor: [String], late: [String]) -> Bool {
        (building && buildingFor.contains("calendar")) || late.contains("calendar")
    }

    /// After the timeout: what is shown, and what didn't come in.
    static func lateLine(_ ids: [String]) -> String? {
        let names = names(ids)
        guard !names.isEmpty else { return nil }
        return "Showing what's here · " + joined(names) + (names.count == 1 ? " hasn't" : " haven't") + " come in yet"
    }
}

extension BriefReady {
    // MARK: Emails and texts as pages of the large card

    /// A to-do's page id, apart from any card's.
    static func todoPageID(_ id: String) -> String { "todo:" + id }

    /// The emails and texts Day's Still to fit used to list: the open to-dos
    /// made from mail or texts, each once, none a card already shows. One per
    /// title, except that different emails or conversations (each its own ref)
    /// with one title are all kept, so a later deadline is never hidden.
    static func messageTodos(_ todos: [ProactiveTodo], cardIDs: Set<String>,
                             isOpen: (ProactiveTodo) -> Bool) -> [ProactiveTodo] {
        var refsByTitle: [String: Set<String>] = [:]
        return todos.filter { todo in
            guard DayTimeline.isMessageSource(todo.source), isOpen(todo),
                  !(todo.cardID.map(cardIDs.contains) ?? false) else { return false }
            let key = DayTimeline.todoKey(todo.title)
            if let refs = refsByTitle[key] {
                guard !todo.ref.isEmpty, !refs.contains(""), !refs.contains(todo.ref) else { return false }
            }
            refsByTitle[key, default: []].insert(todo.ref)
            return true
        }
    }

    /// Its tag: OVERDUE, DUE when it has a date, else TO DO.
    static func todoTag(_ todo: ProactiveTodo, now: Double) -> String {
        guard let due = todo.dueTs else { return "TO DO" }
        return due < now ? "OVERDUE" : "DUE"
    }

    /// "MAIL · TODAY": where it came from and its due line.
    static func todoMeta(_ todo: ProactiveTodo) -> String {
        [DayTimeline.sourceName(todo.source), todo.dueLabel].filter { !$0.isEmpty }.joined(separator: " · ").uppercased()
    }

    /// Who sent it, or nil.
    static func todoFrom(_ todo: ProactiveTodo) -> String? {
        let who = todo.shownWho.trimmingCharacters(in: .whitespaces)
        return who.isEmpty ? nil : "From " + who
    }

    /// What Harbor already did with it.
    static func todoDid(_ todo: ProactiveTodo, addedToDay: Bool) -> String {
        if addedToDay { return "Added to your Day" }
        let from = DayTimeline.sourceName(todo.source) == "Texts" ? "this text" : "this email"
        return "Harbor made a to-do from " + from
    }

    // MARK: Ready's large card in two groups: Today and Earlier

    /// Which group a page of Ready's large card is in: what arrived since local
    /// midnight, or before it.
    enum PageGroup: String, CaseIterable, Equatable {
        case today, earlier
        /// The switch's word: "Today", "Earlier".
        var title: String { self == .today ? "Today" : "Earlier" }
        /// The meta line's leading word: "NEW · MAIL", "EARLIER · MAIL".
        var metaWord: String { self == .today ? "NEW" : "EARLIER" }
    }

    /// Today when the source item arrived at or after the start of `now`'s day
    /// in `calendar` (its time zone); a time still ahead counts as Today. No
    /// usable time (missing, zero or less, not finite) is Earlier.
    static func pageGroup(arrived: Double?, now: Date, calendar: Calendar) -> PageGroup {
        guard let arrived, arrived.isFinite, arrived > 0 else { return .earlier }
        return arrived >= calendar.startOfDay(for: now).timeIntervalSince1970 ? .today : .earlier
    }

    /// A thread's item id: its id without "thread:" (what a card's source and a to-do's ref carry).
    static func threadItem(_ thread: ProactiveThread) -> String {
        thread.id.hasPrefix("thread:") ? String(thread.id.dropFirst("thread:".count)) : thread.id
    }

    /// When an email or text arrived: its own received time.
    static func arrival(_ thread: ProactiveThread) -> Double? { thread.receivedTs }

    /// When a card's source arrived: the latest received time of the threads it
    /// names (a source ref is the thread's item, or its reply reference is the
    /// thread's message); with none listed, the card's own `received_ts` (what
    /// the service stamps on a card made from a message); else nil (Earlier).
    static func arrival(card: ProactiveCard, threads: [ProactiveThread]) -> Double? {
        let refs = Set(card.sources.map(\.ref).filter { !$0.isEmpty })
        let message = card.replyRef["message_id"] ?? ""
        let listed: Double? = threads.filter { thread in
            refs.contains(threadItem(thread)) || refs.contains(thread.id)
                || (!message.isEmpty && thread.replyRef["message_id"] == message)
        }.compactMap(\.receivedTs).filter { $0.isFinite && $0 > 0 }.max()
        return listed ?? card.receivedTs.flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
    }

    /// When the email or text a to-do was made from arrived: its thread's
    /// received time (by the to-do's ref). Its due time is not when it arrived,
    /// so a to-do with no listed thread is nil.
    static func arrival(todo: ProactiveTodo, threads: [ProactiveThread]) -> Double? {
        guard !todo.ref.isEmpty else { return nil }
        return threads.filter { threadItem($0) == todo.ref || $0.id == todo.ref }.compactMap(\.receivedTs).max()
    }

    /// A part of a large card's top row, left to right.
    enum HeadPart: Equatable { case tag, meta, groupSwitch, pager, trailing }

    /// The top of a large card, as rows of parts left to right. What it holds
    /// depends only on how many pages there are, whether Ready is grouped and
    /// the panel's layout; never on which group the page shown is in, what
    /// kind of page it is or how long its meta line is. So a Today page and an
    /// Earlier page have the same head, with the switch, the pager and the
    /// card's own buttons in the same places.
    /// Stacked (the full-width card): one row. Side by side, the half-width
    /// card can't hold the switch, the pager and two buttons on one row, so
    /// the switch always has the row above.
    static func headRows(pages: Int, groups: PageGroups, sideBySide: Bool) -> [[HeadPart]] {
        let switched: Bool = pages > 1 && groups.showsSwitch
        var row: [HeadPart] = [.tag, .meta]
        if switched && !sideBySide { row.append(.groupSwitch) }
        if pages > 1 { row.append(.pager) }
        row.append(.trailing)
        return switched && sideBySide ? [[.groupSwitch], row] : [row]
    }

    /// How many of the card's own buttons the row keeps room for beside the
    /// switch (Later and ✕ on a to-do; ✕ alone on a card), so the switch and
    /// the pager don't shift between a page with one and a page with two.
    static let headButtonSlots = 2

    /// "NEW · MAIL": the group's word ahead of a page's meta line.
    static func groupedMeta(_ group: PageGroup, meta: String) -> String {
        let rest = metaAfterGroup(meta)
        return rest.isEmpty ? group.metaWord : group.metaWord + " · " + rest
    }

    /// A page's meta line as it reads after its group's word. The service
    /// starts a fresh item's line with "NEW" (service/proactive/prepare.py
    /// meta_line), which beside the group's word read "NEW · NEW · MAIL" on a
    /// Today page and "EARLIER · NEW · MAIL" on an Earlier one. The group's
    /// word already says which it is, so that leading "NEW" is dropped.
    static func metaAfterGroup(_ meta: String) -> String {
        var parts = meta.components(separatedBy: " · ")
        if let first = parts.first, first.trimmingCharacters(in: .whitespaces).caseInsensitiveCompare("NEW") == .orderedSame {
            parts.removeFirst()
        }
        return parts.joined(separator: " · ")
    }

    /// Ready's large card's pages split into Today and Earlier, each in the
    /// pages' own order. Turning steps through Today then Earlier and wraps,
    /// so Next past Today's last page is Earlier's first, Previous before
    /// Earlier's first is Today's last, Previous on Today's first is Earlier's
    /// last (Today's last with Earlier empty) and Next on Earlier's last is
    /// Today's first (Earlier's first with Today empty).
    ///
    /// On Ready (`grouped`) the Today | Earlier switch shows whenever there is
    /// more than one page, even with one group empty (its segment then reads
    /// "Today 0" and can't be chosen); the counter is within the shown page's
    /// group; and every page's meta line leads with its group's word, a lone
    /// page's too. The Emails tab's pager is one plain list (`ungrouped`).
    struct PageGroups: Equatable {
        var today: [String]
        var earlier: [String]
        /// Ready's Today and Earlier; false for a plain list (the Emails tab).
        var grouped: Bool

        init(today: [String], earlier: [String], grouped: Bool = true) {
            self.today = today
            self.earlier = earlier
            self.grouped = grouped
        }

        /// One plain list: no switch, no group words, a counter over every page.
        static func ungrouped(_ pages: [String]) -> PageGroups {
            PageGroups(today: pages, earlier: [], grouped: false)
        }

        /// A stable partition of `pages` (id, when its source arrived) by `pageGroup`.
        init(_ pages: [(id: String, arrived: Double?)], now: Date, calendar: Calendar) {
            var today: [String] = [], earlier: [String] = []
            for page in pages {
                if BriefReady.pageGroup(arrived: page.arrived, now: now, calendar: calendar) == .today {
                    today.append(page.id)
                } else {
                    earlier.append(page.id)
                }
            }
            self.init(today: today, earlier: earlier)
        }

        /// Every page in turning order: Today's, then Earlier's.
        var order: [String] { today + earlier }

        /// The switch shows on Ready whenever there is more than one page, even
        /// when every page is in one group.
        var showsSwitch: Bool { grouped && order.count > 1 }

        func ids(in group: PageGroup) -> [String] { group == .today ? today : earlier }

        /// A group with no pages: its segment shows "Today 0", muted, and does nothing.
        func isEmpty(_ group: PageGroup) -> Bool { ids(in: group).isEmpty }

        func group(of id: String) -> PageGroup? {
            today.contains(id) ? .today : earlier.contains(id) ? .earlier : nil
        }

        /// The page a group's segment shows: its first; nil for an empty group.
        func first(of group: PageGroup) -> String? { ids(in: group).first }

        /// The page shown with nothing chosen: Today's first, else Earlier's first.
        var opening: String? { order.first }

        /// The page to show: the chosen one while it is a page; when it left, the
        /// next one still here after it in the order it was last shown in
        /// (`remembered`), wrapping; else the opening page. Always a page that
        /// is here, so never in an empty group.
        func shown(hero: String?, remembered: [String]) -> String? {
            let here = order
            guard let hero else { return opening }
            if here.contains(hero) { return hero }
            if let at = remembered.firstIndex(of: hero) {
                let after = remembered[(at + 1)...] + remembered[..<at]
                if let next = after.first(where: { here.contains($0) }) { return next }
            }
            return opening
        }

        /// The page `step` away from `id` in turning order, wrapping at either
        /// end. An empty group has no pages, so a step never lands in it.
        func step(from id: String, by step: Int) -> String? {
            let here = order
            guard !here.isEmpty else { return nil }
            let at = here.firstIndex(of: id) ?? 0
            return here[((at + step) % here.count + here.count) % here.count]
        }

        /// Where `id` is: 1-based within its group and the group's size on
        /// Ready, else within every page.
        func counter(_ id: String) -> (position: Int, count: Int) {
            let list: [String] = grouped ? (group(of: id).map(ids(in:)) ?? order) : order
            return ((list.firstIndex(of: id) ?? 0) + 1, list.count)
        }

        /// "2 of 4".
        func counterText(_ id: String) -> String {
            let at = counter(id)
            return "\(at.position) of \(at.count)"
        }

        /// "Today, card 2 of 4" on Ready; else "Card 2 of 4".
        func counterLabel(_ id: String) -> String {
            let at = counter(id)
            guard grouped, let group = group(of: id) else { return "Card \(at.position) of \(at.count)" }
            return "\(group.title), card \(at.position) of \(at.count)"
        }

        /// "Next card", or "Next card, Earlier" when the step goes to the other group.
        func arrowLabel(from id: String, by step: Int) -> String {
            let base = step < 0 ? "Previous card" : "Next card"
            guard grouped, let here = group(of: id), let next = self.step(from: id, by: step),
                  let there = group(of: next), there != here else { return base }
            return base + ", " + there.title
        }

        /// A segment's words: "Today 4", "Today 0".
        func segmentTitle(_ group: PageGroup) -> String { "\(group.title) \(ids(in: group).count)" }

        /// A segment's tooltip: what a tap shows ("Show what arrived before
        /// today"), what is showing for the chosen one, or why an empty one does nothing.
        func segmentHelp(_ group: PageGroup, chosen: Bool) -> String {
            if isEmpty(group) { return group == .today ? "Nothing arrived today" : "Nothing from before today" }
            let what = group == .today ? "what arrived today" : "what arrived before today"
            return (chosen ? "Showing " : "Show ") + what
        }

        /// A segment's spoken label: "Today, 4 cards"; "Today, no pages" when empty.
        func segmentLabel(_ group: PageGroup) -> String {
            let count = ids(in: group).count
            guard count > 0 else { return "\(group.title), no pages" }
            return "\(group.title), \(count) card" + (count == 1 ? "" : "s")
        }

        /// The meta line's leading group for `id`: on Ready always (one group
        /// or both, one page or many); never on a plain list.
        func metaGroup(_ id: String) -> PageGroup? { grouped ? group(of: id) : nil }
    }

    // MARK: Analyze now

    /// Analyze now's words: its label, tooltip and what VoiceOver reads, and
    /// whether a tap can start a cycle.
    struct AnalyzeControl: Equatable {
        var label: String
        var help: String
        var spoken: String
        var enabled: Bool
        /// The small spinner beside "Analyzing…".
        var spinner: Bool
    }

    static let analyzeHelp = "Analyze your mail and texts now"

    /// Idle, "Analyze now"; while a cycle runs or a tap is waiting for the
    /// engine to pick it up (`busy`), "Analyzing…", disabled, so a second tap
    /// can't start a second cycle. The header's sparkle reads the same words.
    static func analyzeControl(busy: Bool) -> AnalyzeControl {
        busy ? AnalyzeControl(label: "Analyzing…", help: "Harbor is reading your mail and texts",
                              spoken: "Analyzing your mail and texts", enabled: false, spinner: true)
             : AnalyzeControl(label: "Analyze now", help: analyzeHelp, spoken: analyzeHelp, enabled: true, spinner: false)
    }

    /// Whether READY FOR YOU's empty line carries the labelled Analyze now
    /// button: wherever a cycle can be asked for (nothing read yet, sources
    /// unreadable, all clear), but not while the Brief is still being built
    /// at launch (its sources aren't in; the line says so).
    static func showsAnalyzeButton(building: Bool) -> Bool { showsAnalyze(building: building, busy: false) }

    /// Whether any Analyze now control shows, labelled or the header's
    /// sparkle: never while the Brief is building (the first one after setup,
    /// or after a long gap) or a cycle is running or about to. That cycle is
    /// what Analyze now would start, and its own line already says so
    /// ("Building your Brief…", the progress row); a second control beside it
    /// reads as a second, different thing.
    static func showsAnalyze(building: Bool, busy: Bool) -> Bool { !building && !busy }

    /// The empty line beside that button: a sentence pointing at it ("Tap
    /// Analyze now.", "Tap ✦ to read your mail and texts.") is left out, since
    /// the button is right there. Without the button, the line is as given.
    static func emptyLine(_ line: String, withButton: Bool) -> String {
        guard withButton else { return line }
        let kept = line.replacingOccurrences(of: "\\s*Tap (?:Analyze now|✦)[^.!]*[.!]?", with: "",
                                             options: [.regularExpression, .caseInsensitive])
            .trimmingCharacters(in: .whitespaces)
        return kept.isEmpty ? line : kept
    }

    // MARK: The Emails tab

    /// READY FOR YOU's two tabs: what Harbor got ready, and the emails to read.
    enum Tab: String { case ready, emails }

    /// An email's page id, apart from any card's or to-do's.
    static func emailPageID(_ id: String) -> String { "mail:" + id }

    /// Mail, not texts.
    static func isEmail(_ source: String) -> Bool {
        let source = source.lowercased()
        return source == "mail" || source == "email"
    }

    /// The emails Harbor flagged that are still open, in the Brief's order
    /// (replies first): the Emails tab's pages. Texts stay in NEEDS ATTENTION.
    static func emailThreads(_ threads: [ProactiveThread]) -> [ProactiveThread] {
        threads.filter { isEmail($0.source) }
    }

    /// A drafted reply to an email: a card that sends a draft and whose sources are all mail.
    /// It keeps its draft and Send on the Emails tab. (A reminder made from mail stays on Ready.)
    static func isEmailCard(_ card: ProactiveCard) -> Bool {
        card.action?.sendsDraft == true && !card.sources.isEmpty && card.sources.allSatisfy { isEmail($0.kind) }
    }

    /// The open to-dos made from email that no thread or reply card already shows
    /// (the same email), so an email is never two pages. Another email from the
    /// same sender is its own page.
    static func emailTodos(_ todos: [ProactiveTodo], besides threads: [ProactiveThread],
                           cards: [ProactiveCard]) -> [ProactiveTodo] {
        // "Sam Rivera, recruiter" and "Sam Rivera" are one sender.
        func key(_ who: String) -> String {
            let name = BriefPlate.who(who).split(separator: ",", maxSplits: 1).first.map(String.init) ?? ""
            return name.trimmingCharacters(in: .whitespaces).lowercased()
        }
        var shown = Set(threads.map { key($0.who) })
        for card in cards { for source in card.sources { shown.insert(key(source.who)) } }
        shown.remove("")
        // Each email by its item id: a thread's id is "thread:" + it, a card's source carries it.
        var refs = Set(threads.map { $0.id.hasPrefix("thread:") ? String($0.id.dropFirst("thread:".count)) : $0.id })
        for card in cards { for source in card.sources where !source.ref.isEmpty { refs.insert(source.ref) } }
        refs.remove("")
        return todos.filter { todo in
            guard isEmail(todo.source) else { return false }
            // An older service sends no ref: the same sender stands for the same email.
            return todo.ref.isEmpty ? !shown.contains(key(todo.who)) : !refs.contains(todo.ref)
        }
    }

    /// The to-dos not made from email (texts, anything else): they stay on Ready.
    static func otherTodos(_ todos: [ProactiveTodo]) -> [ProactiveTodo] { todos.filter { !isEmail($0.source) } }

    /// The tab showing, or nil for no tabs (no email is open). The Emails tab
    /// stays while any email is open; it shows by itself when nothing else is ready.
    static func tab(chosen: Tab?, readyItems: Int, emails: Int) -> Tab? {
        guard emails > 0 else { return nil }
        if readyItems == 0 { return .emails }
        return chosen ?? .ready
    }

    /// Whether the Emails tab has the Brief to itself, YOUR LISTS and the footer
    /// left out: only when it is showing because the person chose it. Shown
    /// because nothing else is ready, it sits beside YOUR LISTS, so texts,
    /// to-dos and school stay in reach.
    static func emailsAlone(chosen: Tab?, shown: Tab?) -> Bool { chosen == .emails && shown == .emails }

    /// REPLY when it needs an answer, else TO READ.
    static func emailTag(_ thread: ProactiveThread) -> String { thread.needsReply ? "REPLY" : "TO READ" }

    /// "MAIL · 9:14 AM".
    static func emailMeta(_ thread: ProactiveThread, time: String) -> String {
        ["Mail", time].filter { !$0.isEmpty }.joined(separator: " · ").uppercased()
    }

    /// Its heading: the subject, else the summary.
    static func emailTitle(_ thread: ProactiveThread) -> String {
        let title = thread.title.trimmingCharacters(in: .whitespaces)
        return title.isEmpty ? (thread.summary.isEmpty ? BriefMail.noSubject : thread.summary) : title
    }

    /// The summary under the heading, unless the heading already is it.
    static func emailSummary(_ thread: ProactiveThread) -> String? {
        let summary = thread.summary.trimmingCharacters(in: .whitespaces)
        return summary.isEmpty || summary == emailTitle(thread) ? nil : summary
    }

    /// What Harbor already did with it.
    static func emailDid(_ thread: ProactiveThread) -> String {
        thread.needsReply ? "Harbor flagged this as needing your reply" : "Harbor flagged this as worth reading"
    }

    // MARK: The Emails tab as a board

    /// The Emails tab's three columns: every email at once, by what it needs and when,
    /// in place of paging through them one card at a time.
    enum EmailColumn: String, CaseIterable, Identifiable {
        case actNow, thisWeek, whenever
        var id: String { rawValue }
        var title: String {
            switch self {
            case .actNow: return "ACT NOW"
            case .thisWeek: return "THIS WEEK"
            case .whenever: return "WHENEVER"
            }
        }
        var spoken: String {
            switch self {
            case .actNow: return "Act now"
            case .thisWeek: return "This week"
            case .whenever: return "Whenever"
            }
        }
        /// What lands there, as the column heading's tooltip.
        var help: String {
            switch self {
            case .actNow: return "Replies, and anything due in the next two days"
            case .thisWeek: return "To-dos due this week, and emails from the last two days to read"
            case .whenever: return "Older reads and things due later: no rush"
            }
        }
        /// What an empty column says.
        var empty: String {
            switch self {
            case .actNow: return "Nothing waiting on you"
            case .thisWeek: return "Nothing for this week"
            case .whenever: return "Nothing else"
            }
        }
    }

    /// Due within this long (or overdue): Act now.
    static let actNowWindow: Double = 2 * 86_400
    /// Due within this long: This week; later: Whenever.
    static let thisWeekWindow: Double = 7 * 86_400
    /// An email to read this recent stays in This week; older, Whenever.
    static let freshReadWindow: Double = 2 * 86_400
    /// Rows a column shows at once; the rest scroll, under an "N more" button.
    static let columnRows = 3

    /// A drafted reply always waits on you: Act now.
    static func column(card: ProactiveCard) -> EmailColumn { .actNow }

    /// A reply is Act now; something to read is This week while it is fresh, else Whenever.
    /// One that names a deadline goes by it as a to-do does, unless being fresh is sooner.
    static func column(_ thread: ProactiveThread, now: Double) -> EmailColumn {
        if thread.needsReply { return .actNow }
        let read: EmailColumn
        if let at = thread.receivedTs, now - at < freshReadWindow { read = .thisWeek } else { read = .whenever }
        guard let due = thread.deadlineTs else { return read }
        if due - now < actNowWindow { return .actNow }
        return due - now < thisWeekWindow ? .thisWeek : read
    }

    /// The same, with the email's own dated to-dos counted too (emailTodos leaves them off
    /// the board, as the same email): the soonest column of them all.
    static func column(_ thread: ProactiveThread, todos: [ProactiveTodo], now: Double) -> EmailColumn {
        let item = thread.id.hasPrefix("thread:") ? String(thread.id.dropFirst("thread:".count)) : thread.id
        let order = EmailColumn.allCases
        var best = column(thread, now: now)
        for todo in todos where isEmail(todo.source) && !todo.done && todo.dueTs != nil
            && !todo.ref.isEmpty && todo.ref == item {
            let own = column(todo, now: now)
            if (order.firstIndex(of: own) ?? 0) < (order.firstIndex(of: best) ?? 0) { best = own }
        }
        return best
    }

    /// A to-do goes by its due date: overdue or within two days, Act now; within a week,
    /// or no date, This week; later, Whenever.
    static func column(_ todo: ProactiveTodo, now: Double) -> EmailColumn {
        guard let due = todo.dueTs else { return .thisWeek }
        if due - now < actNowWindow { return .actNow }
        return due - now < thisWeekWindow ? .thisWeek : .whenever
    }

    /// How an email's reply stands, the board's clearest mark: Harbor already wrote
    /// it (one tap to read and send), Harbor can write it when you tap Reply, or neither.
    enum ReplyState: Equatable { case drafted, canDraft, none }

    /// A drafted reply card (isEmailCard) with a draft in it.
    static func replyState(card: ProactiveCard) -> ReplyState {
        // A locked reply may already have gone out: it is no draft one tap from sending.
        if card.action?.isUnconfirmed == true { return .none }
        return (card.action?.draft ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? .none : .drafted
    }

    /// An email that needs a reply and that Harbor can answer from (its message id).
    static func replyState(_ thread: ProactiveThread) -> ReplyState {
        thread.needsReply && thread.canReply ? .canDraft : .none
    }

    /// The words on that mark.
    static func replyMark(_ state: ReplyState) -> String? {
        switch state {
        case .drafted: return "Reply drafted"
        case .canDraft: return "Harbor can draft"
        case .none: return nil
        }
    }

    /// The mark's tooltip: what a tap does, and that nothing goes out without one.
    static func replyMarkHelp(_ state: ReplyState) -> String? {
        switch state {
        case .drafted: return "Harbor already wrote a reply. Open it to read, change or send it; it sends only when you tap Send."
        case .canDraft: return "Tap Reply on it and Harbor writes a draft for you to edit. Nothing sends by itself."
        case .none: return nil
        }
    }

    /// "2 drafted" beside ACT NOW's heading, or nil with none.
    static func draftedCount(_ count: Int) -> String? { count > 0 ? "\(count) drafted" : nil }

    // MARK: The Emails tab as an accordion

    /// The section open on the board: the one chosen, while it holds an email;
    /// else Act now, or the first section with an email in it when Act now is
    /// empty. An empty section never opens (its header says it is empty). The
    /// person can also fold every section (shownSection, tapSection).
    static func openSection(chosen: EmailColumn?, counts: [EmailColumn: Int]) -> EmailColumn {
        if let chosen, (counts[chosen] ?? 0) > 0 { return chosen }
        return EmailColumn.allCases.first { (counts[$0] ?? 0) > 0 } ?? .actNow
    }

    /// What the person chose on the board: nothing yet (the default section
    /// opens), one section, or every section folded. Kept as a string in
    /// ProactiveActions.emailSection: nil, a column's raw value, or `foldedRaw`.
    enum SectionChoice: Equatable {
        case unset, open(EmailColumn), allFolded
    }

    /// emailSection's value for "every section folded".
    static let foldedRaw = "folded"

    static func sectionChoice(_ raw: String?) -> SectionChoice {
        guard let raw else { return .unset }
        if raw == foldedRaw { return .allFolded }
        return EmailColumn(rawValue: raw).map { .open($0) } ?? .unset
    }

    static func sectionRaw(_ choice: SectionChoice) -> String? {
        switch choice {
        case .unset: return nil
        case .open(let column): return column.rawValue
        case .allFolded: return foldedRaw
        }
    }

    /// The section open on the board, or nil with every one folded. Folded by
    /// the person, the board stays folded (the default never springs back);
    /// otherwise as openSection(chosen:counts:).
    static func shownSection(_ choice: SectionChoice, counts: [EmailColumn: Int]) -> EmailColumn? {
        switch choice {
        case .allFolded: return nil
        case .unset: return openSection(chosen: nil, counts: counts)
        case .open(let column): return openSection(chosen: column, counts: counts)
        }
    }

    /// A tap on a section's header (or chevron): what the board does.
    struct SectionTap: Equatable {
        /// The choice after the tap.
        var choice: SectionChoice
        /// The opened email's card closes with it (as its ✕ does: nothing sent).
        var closesEmail: Bool
    }

    /// The open section's header folds it (every section folded); a folded
    /// one's opens it and folds the rest; an empty one does nothing (nil).
    /// The opened email (`emailIn`: the section its email is in, nil for none
    /// open) closes when its section folds, and when another section opens:
    /// it stays only while its own section is the one open.
    static func tapSection(_ tapped: EmailColumn, choice: SectionChoice, counts: [EmailColumn: Int],
                           emailIn: EmailColumn?) -> SectionTap? {
        guard (counts[tapped] ?? 0) > 0 else { return nil }
        if tapped == shownSection(choice, counts: counts) {
            return SectionTap(choice: .allFolded, closesEmail: emailIn == tapped)
        }
        return SectionTap(choice: .open(tapped), closesEmail: emailIn != nil && emailIn != tapped)
    }

    /// "· 5 drafted" after Act now's count; nil for another section or none drafted.
    static func sectionDrafted(_ column: EmailColumn, drafted: Int) -> String? {
        guard column == .actNow, let count = draftedCount(drafted) else { return nil }
        return "· " + count
    }

    /// A header as one line of text: "ACT NOW 7 · 5 drafted".
    static func sectionHeader(_ column: EmailColumn, count: Int, drafted: Int) -> String {
        ([column.title, "\(count)"] + [sectionDrafted(column, drafted: drafted)].compactMap { $0 }).joined(separator: " ")
    }

    /// How VoiceOver reads a header: "Act now, 7 emails, 5 drafted, expanded".
    static func sectionSpoken(_ column: EmailColumn, count: Int, drafted: Int, open: Bool) -> String {
        var parts: [String] = [column.spoken, count == 1 ? "1 email" : "\(count) emails"]
        if column == .actNow, drafted > 0 { parts.append("\(drafted) drafted") }
        parts.append(open ? "expanded" : "collapsed")
        return parts.joined(separator: ", ")
    }

    /// Distinct senders shown in a folded section's preview.
    static let previewSenders = 3

    /// A folded section's preview: the first few distinct senders in order, and
    /// how many of its emails are from someone else (+N). Blank names are skipped.
    static func senderPreview(_ senders: [String], limit: Int = previewSenders) -> (names: [String], more: Int) {
        var names: [String] = []
        for raw in senders {
            let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            if name.isEmpty || names.contains(name) { continue }
            if names.count == limit { break }
            names.append(name)
        }
        let covered = senders.filter { names.contains($0.trimmingCharacters(in: .whitespacesAndNewlines)) }.count
        return (names, senders.count - covered)
    }

    /// "A, B, C +6"; "" with no names.
    static func senderPreviewText(_ senders: [String], limit: Int = previewSenders) -> String {
        let preview = senderPreview(senders, limit: limit)
        let names = preview.names.joined(separator: ", ")
        guard preview.more > 0 else { return names }
        return names.isEmpty ? "+\(preview.more)" : names + " +\(preview.more)"
    }

    /// Text on one line: line breaks and runs of spaces as one space.
    static func oneLine(_ text: String) -> String {
        text.split(whereSeparator: { $0.isWhitespace || $0.isNewline }).joined(separator: " ")
    }

    /// The first of `candidates` with words in it, on one line; "" for none.
    static func firstText(_ candidates: [String]) -> String {
        candidates.lazy.map(oneLine).first { !$0.isEmpty } ?? ""
    }

    /// A row's gist of a drafted reply: what the EMAIL says, never the draft:
    /// its thread's summary, else what the reply answers, else the quoted line,
    /// else the card's title; the thread's own gist from the service before
    /// all of them. Each as gistText cleans it, the row's `sender`
    /// already shown before it.
    static func rowGist(card: ProactiveCard, thread: ProactiveThread?, sender: String = "") -> String {
        if let given = thread?.gist { return oneLine(given) }
        return gist([thread?.summary ?? "", answers(card.context), card.sources.first?.quote ?? "", card.title], sender: sender)
    }

    /// An email's gist: the service's own gist, else its summary, else its subject.
    static func rowGist(_ thread: ProactiveThread, sender: String = "") -> String {
        if let given = thread.gist { return oneLine(given) }
        return gist([thread.summary, thread.title], sender: sender)
    }

    /// A mail to-do's gist: the quoted line, else its title.
    static func rowGist(_ todo: ProactiveTodo, sender: String = "") -> String {
        gist([todo.quote, todo.title], sender: sender)
    }

    /// The first candidate gistText keeps; when it keeps none, the first with
    /// words in it as it is (a row never goes blank over a rule).
    static func gist(_ candidates: [String], sender: String) -> String {
        candidates.lazy.compactMap { gistText($0, sender: sender) }.first ?? firstText(candidates)
    }

    /// Verbs the service's summaries open with after the sender's name
    /// ("Ed emailed: …", triage.template_summary; "… emailed you — details withheld").
    static let gistVerbs = ["emailed", "wrote", "sent", "texted", "messaged", "says", "said", "asks", "asked",
                            "replied", "forwarded", "shared"]

    /// One gist candidate made fit for "Sender — gist", or nil to try the next:
    /// on one line; "<Sender> emailed:" (or wrote, sent, texted… with "you"
    /// or a dash in place of the colon) dropped when it names the row's sender;
    /// nil when nothing but that is left ("Ed emailed you.") and for text with a
    /// hole in it (an ellipsis before more words; one at the end is fine).
    static func gistText(_ raw: String, sender: String) -> String? {
        var text = oneLine(raw)
        let name = oneLine(sender)
        if !name.isEmpty, text.lowercased().hasPrefix(name.lowercased()) {
            let rest = text.dropFirst(name.count)
            let verbs = gistVerbs.joined(separator: "|")
            let pattern = "^\\s+(?:\(verbs))(?:\\s+you)?\\s*(?::|—|–|-(?=\\s))\\s*"
            if let range = rest.range(of: pattern, options: [.regularExpression, .caseInsensitive]) {
                text = String(rest[range.upperBound...])
            } else if rest.range(of: "^\\s+(?:\(verbs))(?:\\s+you)?\\s*[.!]?$",
                                 options: [.regularExpression, .caseInsensitive]) != nil {
                return nil
            }
        }
        text = text.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty, !hasHole(text) else { return nil }
        return text
    }

    /// An ellipsis ("…" or "...") with words after it: the summary left a gap.
    static func hasHole(_ text: String) -> Bool {
        let tail = CharacterSet.whitespaces.union(CharacterSet(charactersIn: ".…!?\"'”’)]"))
        let body = text.trimmingCharacters(in: tail)
        return body.contains("…") || body.contains("...")
    }

    /// What a drafted reply answers, as the service writes it ("Subject — “quote”",
    /// or "Subject — Mon: “quote”"): one of the two, since the row already has a
    /// dash after its sender. The quote when it says something (three words or
    /// more, no hole, not just the subject again), else the subject. Anything
    /// else is kept as it is.
    static func answers(_ context: String) -> String {
        let text = oneLine(context)
        guard let dash = text.range(of: " — "), text.hasSuffix("”") else { return text }
        let subject = text[..<dash.lowerBound].trimmingCharacters(in: .whitespaces)
        let quote = text[dash.upperBound...].trimmingCharacters(in: .whitespaces)
        guard let open = quote.firstIndex(of: "“") else { return text }
        let words = quote[quote.index(after: open)...].dropLast().trimmingCharacters(in: .whitespaces)
        let says = words.split(separator: " ").count >= 3 && !hasHole(words)
            && words.lowercased() != subject.lowercased()
        return says || subject.isEmpty ? quote : subject
    }

    /// How VoiceOver reads a row: "Reply drafted. Sender. Gist".
    static func rowSpoken(reply: ReplyState, sender: String, gist: String) -> String {
        let mark: String? = reply == .drafted ? replyMark(.drafted) : nil
        return [mark, sender, gist].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: ". ")
    }

    /// Rows an open section shows at once: fewer while an email is open above the
    /// board, so the two fit the notch's cap; the rest wait under "N more".
    static func sectionRows(emailOpen: Bool) -> Int { emailOpen ? 3 : 6 }

    /// Of `total` rows, how many show and how many wait under "N more".
    static func rowsShown(total: Int, limit: Int) -> (shown: Int, more: Int) {
        let shown = min(max(0, total), max(0, limit))
        return (shown, max(0, total) - shown)
    }

    // MARK: The Emails tab's opened email

    /// Which kind of page is open above the board.
    enum OpenedKind { case card, todo, email }

    /// A control's words: its tooltip and what VoiceOver reads.
    struct ControlWords: Equatable { var help: String; var spoken: String }

    static let closeEmail = "Close this email"

    /// The large card's ✕. Opened on the Emails board it only closes the email
    /// (the board stays, nothing is sent to the service); on Ready it is Dismiss
    /// for a card and Clear for a to-do, as always. An email page on Ready has none.
    static func headGlyph(_ kind: OpenedKind, onBoard: Bool) -> ControlWords? {
        if onBoard { return ControlWords(help: closeEmail, spoken: closeEmail) }
        return letGo(kind)
    }

    /// Dismiss (a card) or Clear (a to-do): the ✕ on Ready, and a quiet text
    /// button in the action row of an email opened on the board. An email page
    /// has Done for that already, so none.
    static func letGo(_ kind: OpenedKind) -> ControlWords? {
        switch kind {
        case .card: return ControlWords(help: "Dismiss: Harbor won't bring this one back", spoken: "Dismiss")
        case .todo: return ControlWords(help: "Clear: take it off your to-dos", spoken: "Clear")
        case .email: return nil
        }
    }

    /// The address in "Name <address>", or a bare address; "" for none.
    static func address(_ raw: String) -> String {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if let open = text.lastIndex(of: "<"), let close = text.lastIndex(of: ">"), open < close {
            let inner = text[text.index(after: open)..<close].trimmingCharacters(in: .whitespaces)
            return inner.contains("@") ? inner : ""
        }
        return text.contains("@") && !text.contains(" ") ? text : ""
    }

    /// The name in "Name <address>"; "" when it is only an address.
    static func addressName(_ raw: String) -> String {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let open = text.lastIndex(of: "<") else { return text.contains("@") ? "" : text }
        return text[..<open].trimmingCharacters(in: CharacterSet(charactersIn: "\" ").union(.whitespaces))
    }

    /// Who a drafted reply answers: its source's sender, and the address the
    /// reply goes to (the sender's own, for an email reply). The service sends
    /// no sender address of its own, so a card that isn't an email reply has none.
    static func cardSender(_ card: ProactiveCard) -> (name: String, address: String) {
        let recipient = card.action?.method == "email_reply" ? (card.action?.recipient ?? "") : ""
        let source = BriefPlate.who(card.sources.first?.who ?? "")
        let name = source.isEmpty ? addressName(recipient) : source
        return (name, address(recipient))
    }

    /// "Dana Okafor · dana@example.edu", either part alone, or nil for neither.
    static func senderLine(name: String, address: String) -> String? {
        let name = name.trimmingCharacters(in: .whitespaces)
        let address = address.trimmingCharacters(in: .whitespaces)
        let parts = [name, address.lowercased() == name.lowercased() ? "" : address].filter { !$0.isEmpty }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    /// "From Dana Okafor, dana@example.edu", for VoiceOver.
    static func senderSpoken(name: String, address: String) -> String? {
        senderLine(name: name, address: address).map { "From " + $0.replacingOccurrences(of: " · ", with: ", ") }
    }

    /// "Arrived 9:14 AM" (or "Arrived Mon"); nil with no time.
    static func arrivedLine(_ time: String) -> String? {
        let time = time.trimmingCharacters(in: .whitespaces)
        return time.isEmpty ? nil : "Arrived " + time
    }

    /// The thread a drafted reply answers, the latest of those it names (as
    /// `arrival(card:threads:)` matches them): its subject, summary and time.
    static func cardThread(_ card: ProactiveCard, threads: [ProactiveThread]) -> ProactiveThread? {
        let refs = Set(card.sources.map(\.ref).filter { !$0.isEmpty })
        let message = card.replyRef["message_id"] ?? ""
        return threads.filter { thread in
            refs.contains(threadItem(thread)) || refs.contains(thread.id)
                || (!message.isEmpty && thread.replyRef["message_id"] == message)
        }.max { ($0.receivedTs ?? -.infinity) < ($1.receivedTs ?? -.infinity) }
    }

    /// The subject line under a drafted reply's title: the email's own subject,
    /// whole; nil when there is none or the title already says it.
    static func cardSubject(_ card: ProactiveCard, thread: ProactiveThread?) -> String? {
        let subject = oneLine(thread?.title ?? "")
        return subject.isEmpty || subject == oneLine(card.title) ? nil : subject
    }

    /// What the opened reply's email says, above the draft (up to
    /// `openedExcerptLines`): the same choice as the row's gist, less the title.
    static func cardExcerpt(_ card: ProactiveCard, thread: ProactiveThread?) -> String? {
        let text = firstText([thread?.summary ?? "", card.context, card.sources.first?.quote ?? ""])
        return text.isEmpty ? nil : text
    }

    /// Lines the opened email's summary shows before More, and its drafted reply.
    static let openedExcerptLines = 4
    static let openedDraftLines = 3
}

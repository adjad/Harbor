import AppKit
import Carbon
import CryptoKit
import Foundation
import Network
import CoreFoundation

// Local callback admission complements the server generation fence. A delayed
// begin response cannot start an older scan after a newer capture was accepted.
private final class MailIdentityCaptureOrder {
    private let lock = NSLock()
    private var request = 0
    private var session: String?
    private var generation = 0
    private var sessionRequest = 0
    private var retiredSessions: Set<String> = []

    func begin() -> Int {
        lock.lock(); defer { lock.unlock() }
        request += 1
        return request
    }

    func accept(session next: String, generation nextGeneration: Int, request: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        if next == session {
            guard nextGeneration > generation else { return false }
        } else {
            guard request > sessionRequest, !retiredSessions.contains(next) else { return false }
            if let session { retiredSessions.insert(session) }
            session = next
        }
        generation = nextGeneration
        sessionRequest = max(sessionRequest, request)
        return true
    }

    func isSuperseded(session candidate: String, generation candidateGeneration: Int) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return candidate == session && candidateGeneration < generation
    }

}

// Reads recent Mail.app inbox headers. H2 records use ASCII 1 between fields:
// H2, timestamp, R/U, account label, native account ID, sender name, sender
// address, Message-ID, subject, native message ID. The Python reader also
// accepts older nine-field H2 and pipe rows.
// The R/U field is Mail's read status. The Python side accepts earlier pipe
// rows with or without it, so caches written by older builds still parse.
// via AppleScript and pushes them to the backend, which can then summarize a
// specific day (not just "the last N messages"). Lives in the Swift app
// because Mail Automation (TCC) is per-process: NSAppleScript runs in-process
// as Harbor.app, so the prompt reads "Harbor wants to control Mail" and, once
// granted, actually works — unlike the separate Python backend.
//
// PER-ACCOUNT, not the unified inbox. Mail's application-level `inbox` is a
// CONCATENATION of each account's inbox, not a date-merged view: with two
// accounts linked, `messages of inbox` returns all 18K of account A
// (newest-first), and only then account B's. Every scan here is a top-N or a
// batched walk from index 1, so a second account sat entirely past the end of
// every scan and was invisible to Harbor — no headers, no raw bodies, and (since
// the history walk exits at the first message older than its 2-year cutoff)
// no history either. Scanning each account's own INBOX separately and merging
// by date is what makes a second account actually appear.
final class MailReader {
    private var timer: Timer?
    private let dbReader = MailDBReader(enabledOnly: true)

    // 200 (not 25) so a full day's mail is actually covered, not just the
    // newest handful — a summary of "today" needs everything from today, not
    // a truncated top-N that might not even reach back that far. Applied PER
    // ACCOUNT: a quiet account (a school address) must not be crowded out of
    // the cache by a noisy one, and the backend filters by account AFTER
    // reading the cache (email_tools.py's `_filter_account`), so depth has to
    // exist per account for an account-scoped question to have anything to
    // answer from.
    private let headerLimit = 200

    // Safety CEILING (not the expected count) on total messages scanned per
    // account across all history batches — exists so a bad assumption
    // (unexpected message ordering, a huge mailbox) can't turn this into an
    // unbounded scan. Measured cost on this account's ~3.6K messages/year is a
    // few minutes total, which is why this runs on its own slow timer (see
    // syncHistory) instead of the 5-min cadence the recent scan uses.
    //
    // Raised from 6000 to 12000 alongside the cutoff below moving from 1 year
    // to 2 (2026-08-19, user request: "increase the email history range").
    // Doubling the CUTOFF without also doubling this ceiling would have been a
    // silent no-op for anyone near the old cap: at ~3.6K/year, 2 years of real
    // mail is ~7.2K messages, which the old 6000 ceiling would have truncated
    // BEFORE the new 730-day cutoff was ever reached — so the range would look
    // increased in the code while staying unchanged for the user.
    private let historyCap = 12000
    // Split into BATCHES (see historyBatchScript/syncHistory) rather than one
    // single call: a year's worth is a multi-minute scan on a large mailbox,
    // and a single NSAppleScript call has no way to report progress mid-run —
    // batching is what makes the live progress bar (SyncProgress.shared)
    // possible, not just a chunking convenience.
    private let historyBatchSize = 500

    // Full RAW content (`content of m`) is the SLOW AppleScript call — it
    // decodes the whole message body — so its scan is deliberately shallower
    // than the header one. Per account, not shared: a shared 50 left each of
    // three accounts only 20 bodies, so a busy account pushed a quieter one's
    // last week of text out of every search. Each account keeps its own window:
    // the last 24 hours, at least 50 and at most 150 messages (MailRawWindow),
    // read 50 per call so the cost of each call stays what one account's was.

    // MARK: - AppleScript fragments

    // Mail account names are user-editable free text and land inside AppleScript
    // string literals below, so they have to be escaped — an account named with
    // a quote would otherwise produce a syntax error and silently drop that
    // account from every scan.
    private func esc(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\")
         .replacingOccurrences(of: "\"", with: "\\\"")
    }

    // AppleScript dates don't give epoch seconds directly, and formatting via
    // "as string" is locale-dependent and painful to parse reliably. The
    // standard robust trick: build a reference date at a known moment
    // (2001-01-01, AppleScript's own epoch) via property assignment
    // (locale-independent, unlike parsing a date string literal), then subtract
    // to get a plain number of seconds, and add the fixed offset to Unix epoch
    // (1970-01-01) — 978307200s — so Python gets an ordinary POSIX timestamp
    // with zero parsing ambiguity. AppleScript dates carry no time zone, so that
    // number counts LOCAL wall-clock seconds; the scripts compare on that clock,
    // and every row is moved to Unix time in Swift (HistoryMerge.unixSeconds),
    // with the offset on the message's own date, before it is posted.
    private let refDateSetup = """
        set refDate to current date
        set year of refDate to 2001
        set month of refDate to 1
        set day of refDate to 1
        set time of refDate to 0
    """

    // Field cleaners, defined outside `tell application "Mail"` and called as `my ...`.
    // A subject folded over two lines or a body that happens to hold a control
    // character is still the user's mail: the record separators in it become spaces
    // instead of costing the message (or, for the raw scan, the whole account).
    // harborLine: one-line display text (header fields) — SOH, STX, LF and CR become spaces.
    // harborText: raw-record text, which keeps its line breaks — only SOH and STX go.
    // harborID: an identifier (address, Message-ID) is never rewritten: "" when unsafe.
    static let fieldCleaners = """
    on harborReplace(t, marks)
        set t to t as text
        set oldDelims to AppleScript's text item delimiters
        set AppleScript's text item delimiters to marks
        set parts to text items of t
        set AppleScript's text item delimiters to " "
        set t to parts as text
        set AppleScript's text item delimiters to oldDelims
        return t
    end harborReplace
    on harborLine(t)
        return harborReplace(t, {(ASCII character 1), (ASCII character 2), (ASCII character 10), (ASCII character 13)})
    end harborLine
    on harborText(t)
        return harborReplace(t, {(ASCII character 1), (ASCII character 2)})
    end harborText
    on harborID(t)
        set t to t as text
        if (t contains (ASCII character 1)) or (t contains (ASCII character 2)) or (t contains (ASCII character 10)) or (t contains (ASCII character 13)) then return ""
        return t
    end harborID

    """

    // Resolve the message list to scan. `account == nil` means the legacy
    // unified inbox — kept as the fallback for when account enumeration itself
    // fails (see accountNames), so a broken enumeration degrades to the old
    // single-account-correct behaviour instead of syncing nothing at all.
    //
    // "INBOX" is the IMAP-standard name and what both Gmail and Google
    // Workspace accounts use; the "Inbox" retry covers account types that
    // localize/capitalize it differently. Failure of both lookups propagates
    // so raw coverage cannot mistake an unreadable account for an empty one.
    private func inboxSource(_ account: AccountTarget?) -> String {
        guard let account else { return "        set theMessages to messages of inbox" }
        let nativeID = esc(account.id)
        let capturedLabel = esc(account.label)
        return """
                considering case
                    set matches to every account whose id is "\(nativeID)"
                    if (count of matches) is not 1 then error "Account identity changed."
                    set scanAccount to item 1 of matches
                    if not enabled of scanAccount then error "Account disabled."
                    if ((id of scanAccount) as text) is not "\(nativeID)" then error "Account identity changed."
                    if ((name of scanAccount) as text) is not "\(capturedLabel)" then error "Account label changed."
                end considering
                set theMessages to {}
                try
                    set theMessages to messages of (mailbox "INBOX" of scanAccount)
                on error
                    set theMessages to messages of (mailbox "Inbox" of scanAccount)
                end try
        """
    }

    // Sets `acctName` for the current message `m`. When scanning a specific
    // account it's just the known name — cheaper AND always populated, unlike
    // the unified-inbox path's `account of (mailbox of m)` lookup, which is a
    // per-message round trip and comes back blank for an odd mailbox with no
    // normal account. Wrapped in its own try there so such a message drops its
    // account tag rather than dropping the whole row.
    private func acctNameFragment(_ account: AccountTarget?) -> String {
        guard let account else {
            return """
                        set acctName to ""
                        try
                            set acctName to name of (account of (mailbox of m))
                        end try
            """
        }
        return "                set acctName to \"\(esc(account.label))\""
    }

    // Recent header scan for one account (or the unified inbox when nil).
    private func headerScript(account: AccountTarget?, limit: Int) -> String {
        let capName = esc(account?.label ?? "Mail")
        return Self.fieldCleaners + """
        tell application "Mail"
        \(refDateSetup)
            set FS to ASCII character 1
            set output to ""
            set capName to "\(capName)"
            set capID to "\(esc(account?.id ?? "*"))"
            set skippedCount to 0
        \(inboxSource(account))
            set n to count of theMessages
            set lim to \(limit)
            if n < lim then set lim to n
            repeat with i from 1 to lim
                set m to item i of theMessages
                try
                    set epochSecs to ((date received of m) - refDate) + 978307200
                    set readFlag to "U"
                    try
                        if (read status of m) then set readFlag to "R"
                    end try
        \(acctNameFragment(account))
                    set acctID to ""
                    try
                        set acctID to (id of (account of (mailbox of m))) as text
                    end try
                    considering case
                        if "\(esc(account?.id ?? ""))" is not "" and acctID is not "\(esc(account?.id ?? ""))" then error "Message account identity changed."
                    end considering
                    set senderName to (sender of m) as text
                    try
                        set senderName to (extract name from sender of m) as text
                    end try
                    set senderAddress to ""
                    try
                        set senderAddress to (extract address from sender of m) as text
                    end try
                    set msgID to ""
                    try
                        set msgID to (message id of m) as text
                    end try
                    set nativeID to ""
                    try
                        set nativeID to "mail:" & ((id of m) as text)
                    end try
                    set subj to my harborLine((subject of m) as text)
                    set senderName to my harborLine(senderName)
                    set senderAddress to my harborID(senderAddress)
                    set msgID to my harborID(msgID)
                    set nativeID to my harborID(nativeID)
                    set headerFields to {acctName, acctID}
                    repeat with fieldValue in headerFields
                        set fieldText to contents of fieldValue
                        if (fieldText contains FS) or (fieldText contains linefeed) or (fieldText contains return) then error "Unsafe Mail header separator"
                    end repeat
                    set output to output & "H2" & FS & epochSecs & FS & readFlag & FS & acctName & FS & acctID & FS & senderName & FS & senderAddress & FS & msgID & FS & subj & FS & nativeID & linefeed
                on error
                    set skippedCount to skippedCount + 1
                end try
            end repeat
            set capHit to "0"
            if n >= \(limit) then set capHit to "1"
            if (capName contains FS) or (capName contains linefeed) or (capName contains return) then set capName to "Mail"
            if (capID contains FS) or (capID contains linefeed) or (capID contains return) then set capID to ""
            set output to output & "C2" & FS & capName & FS & capID & FS & lim & FS & skippedCount & FS & capHit & linefeed
            return output
        end tell
        """
    }

    // One history batch: scan messages [start, start+count) of one account's
    // inbox for the header-only history cache, stopping early at the 2-year
    // cutoff (raised from 1 year 2026-08-19). Messages come back newest-first
    // (verified against a real 18K-message inbox, and again per-account), so
    // once one falls older than the cutoff everything after it is older too —
    // the cutoff check is a real optimization, not just a safety net, since it
    // means this only walks the messages actually received in the last 2 years
    // rather than the whole mailbox.
    //
    // Returns "DONE"|"CONTINUE" as the first line (whether the caller should
    // keep going) followed by this batch's header lines — encoding both in one
    // string return keeps this a plain NSAppleScript string result instead of
    // needing multi-value AppleEventDescriptor parsing.
    //
    // `cutoff` nil = the full 730-day window. A unix-epoch cutoff makes this an
    // INCREMENTAL walk: the same newest-first early exit then stops at the
    // newest row the previous walk already holds (minus a margin), so a normal
    // tick reads a day or so of mail instead of two years (see HistoryMerge).
    private func historyBatchScript(account: AccountTarget?, start: Int, count: Int,
                                    cutoff: Double? = nil) -> String {
        Self.fieldCleaners + """
        tell application "Mail"
        \(refDateSetup)
            set FS to ASCII character 1
            set cutoffSecs to \(HistoryMerge.appleScriptCutoff(cutoff))
        \(inboxSource(account))
            set n to count of theMessages
            set startIdx to \(start)
            set endIdx to startIdx + \(count) - 1
            if endIdx > n then set endIdx to n
            if startIdx > n then return "DONE" & linefeed & "C2" & FS & "\(esc(account?.label ?? "Mail"))" & FS & "\(esc(account?.id ?? "*"))" & FS & "0" & FS & "0" & FS & "0" & linefeed
            set output to ""
            set stoppedEarly to false
            set attemptedCount to 0
            set skippedCount to 0
            set scanAcctName to "Mail"
            set scanAcctID to "\(esc(account?.id ?? "*"))"
            set scanAcctName to "\(esc(account?.label ?? "Mail"))"
            repeat with i from startIdx to endIdx
                set attemptedCount to attemptedCount + 1
                try
                    set m to item i of theMessages
                    set epochSecs to ((date received of m) - refDate) + 978307200
                    if epochSecs < cutoffSecs then
                        set stoppedEarly to true
                        exit repeat
                    end if
                    set readFlag to "U"
                    try
                        if (read status of m) then set readFlag to "R"
                    end try
        \(acctNameFragment(account))
                    set acctID to ""
                    try
                        set acctID to (id of (account of (mailbox of m))) as text
                    end try
                    if scanAcctID is "" then set scanAcctID to acctID
                    considering case
                        if "\(esc(account?.id ?? ""))" is not "" and acctID is not "\(esc(account?.id ?? ""))" then error "Message account identity changed."
                    end considering
                    set senderName to (sender of m) as text
                    try
                        set senderName to (extract name from sender of m) as text
                    end try
                    set senderAddress to ""
                    try
                        set senderAddress to (extract address from sender of m) as text
                    end try
                    set msgID to ""
                    try
                        set msgID to (message id of m) as text
                    end try
                    set nativeID to ""
                    try
                        set nativeID to "mail:" & ((id of m) as text)
                    end try
                    set subj to my harborLine((subject of m) as text)
                    set senderName to my harborLine(senderName)
                    set senderAddress to my harborID(senderAddress)
                    set msgID to my harborID(msgID)
                    set nativeID to my harborID(nativeID)
                    set headerFields to {acctName, acctID}
                    repeat with fieldValue in headerFields
                        set fieldText to contents of fieldValue
                        if (fieldText contains FS) or (fieldText contains linefeed) or (fieldText contains return) then error "Unsafe Mail header separator"
                    end repeat
                    set output to output & "H2" & FS & epochSecs & FS & readFlag & FS & acctName & FS & acctID & FS & senderName & FS & senderAddress & FS & msgID & FS & subj & FS & nativeID & linefeed
                on error
                    set skippedCount to skippedCount + 1
                end try
            end repeat
            if (scanAcctName contains FS) or (scanAcctName contains linefeed) or (scanAcctName contains return) then set scanAcctName to "Mail"
            if (scanAcctID contains FS) or (scanAcctID contains linefeed) or (scanAcctID contains return) then set scanAcctID to ""
            if attemptedCount > 0 then set output to output & "C2" & FS & scanAcctName & FS & scanAcctID & FS & attemptedCount & FS & skippedCount & FS & "0" & linefeed
            if stoppedEarly or endIdx >= n then
                return "DONE" & linefeed & output
            else
                return "CONTINUE" & linefeed & output
            end if
        end tell
        """
    }

    // Second pass: full RAW content (account, sender address, recipient
    // addresses, subject, body) for view_emails — verbatim lookups (order
    // numbers, pickup times, party details), not the summarize_emails digest.
    // Unlike headers, this deliberately does NOT extend to a year (a year of
    // full bodies is impractical both in scan time and in what the backend
    // would have to hold/transmit at once).
    //
    // FS/RS are control characters (SOH / STX), not "|" or linefeed — a raw
    // email body routinely contains both, which would otherwise corrupt the
    // record boundaries the header format gets away with because subjects
    // don't.
    //
    // One BATCH of the account's body window (MailRawWindow): messages [start, start+count),
    // stopping at the first one past the floor that is older than `cutoff`. The head record
    // says whether the window goes on, the last index read and which indexes were unreadable.
    private func rawScript(account: AccountTarget?, start: Int, count: Int, cutoff: Double) -> String {
        Self.fieldCleaners + """
        tell application "Mail"
        \(refDateSetup)
            set FS to ASCII character 1
            set RS to ASCII character 2
            set output to ""
            set skippedList to ""
            set cutoffSecs to \(HistoryMerge.appleScriptCutoff(cutoff))
            set floorIdx to \(MailRawWindow.floor)
        \(inboxSource(account))
            set n to count of theMessages
            set startIdx to \(start)
            set endIdx to startIdx + \(count) - 1
            if endIdx > n then set endIdx to n
            set lastIdx to startIdx - 1
            set stoppedEarly to false
            repeat with i from startIdx to endIdx
                set m to item i of theMessages
                try
                    set epochSecs to ((date received of m) - refDate) + 978307200
                    if i > floorIdx and epochSecs < cutoffSecs then
                        set stoppedEarly to true
                        exit repeat
                    end if
                    set readFlag to "U"
                    try
                        if (read status of m) then set readFlag to "R"
                    end try
        \(acctNameFragment(account))
                    set toAddrs to {}
                    repeat with r in (to recipients of m)
                        set end of toAddrs to (address of r)
                    end repeat
                    set oldDelims to AppleScript's text item delimiters
                    set AppleScript's text item delimiters to ", "
                    set toLine to toAddrs as string
                    set AppleScript's text item delimiters to oldDelims
                    -- Cc: mail that copies the user is addressed to them too (the
                    -- Brief's list-mail rule reads To and Cc). Its own try: a
                    -- message whose Cc can't be read keeps its record, Cc empty.
                    set ccLine to ""
                    try
                        set ccAddrs to {}
                        repeat with r in (cc recipients of m)
                            set end of ccAddrs to (address of r)
                        end repeat
                        set AppleScript's text item delimiters to ", "
                        set ccLine to ccAddrs as string
                        set AppleScript's text item delimiters to oldDelims
                    on error
                        set AppleScript's text item delimiters to oldDelims
                        set ccLine to ""
                    end try
                    -- message id (the RFC Message-ID header) is the only stable
                    -- handle a tool can use to come back and act on THIS
                    -- message later — reply to it, mark it read, archive it.
                    -- Index position can't serve: the inbox reorders on every
                    -- new arrival, so a stored index silently points at a
                    -- different message minutes later. Wrapped in its own try
                    -- because a draft or a malformed message can lack one, and
                    -- losing the whole record over a missing id would be worse
                    -- than an empty field the tools simply can't act on.
                    set msgId to ""
                    try
                        set msgId to (message id of m) as string
                    end try
                    set acctID to (id of (account of (mailbox of m))) as text
                    considering case
                        if "\(esc(account?.id ?? ""))" is not "" and acctID is not "\(esc(account?.id ?? ""))" then error "Message account identity changed."
                    end considering
                    -- A separator inside the text (a body that happens to hold SOH or
                    -- STX) becomes a space; the account fields are never rewritten.
                    set rowFields to {epochSecs as text, readFlag as text, acctName as text, acctID, my harborText((sender of m) as text), my harborText(toLine as text), my harborText((subject of m) as text), my harborID(msgId as text), my harborText((content of m) as text), my harborText(ccLine as text)}
                    repeat with fieldValue in rowFields
                        set fieldText to contents of fieldValue
                        if (fieldText contains FS) or (fieldText contains RS) then error "Mail raw field contains a reserved record separator." number -2700
                    end repeat
                    set output to output & (item 1 of rowFields) & FS & (item 2 of rowFields) & FS & (item 3 of rowFields) & FS & (item 4 of rowFields) & FS & (item 5 of rowFields) & FS & (item 6 of rowFields) & FS & (item 7 of rowFields) & FS & (item 8 of rowFields) & FS & (item 9 of rowFields) & FS & (item 10 of rowFields) & RS
                on error
                    -- One unreadable message costs only itself. Its index is recorded, and
                    -- syncRaw reports the account (and the scan) as not decode-complete,
                    -- so nothing claims uniqueness among the rows that were read.
                    set skippedList to skippedList & i & ","
                end try
                set lastIdx to i
            end repeat
            set moreFlag to "0"
            if (not stoppedEarly) and endIdx < n then set moreFlag to "1"
            return "BATCH" & FS & moreFlag & FS & lastIdx & FS & skippedList & RS & output
        end tell
        """
    }

    // Enabled accounts, one native-ID/name pair per line. Cheap (accounts, not messages), and
    // it drives every scan below — a disabled account is skipped here rather
    // than left to fail per-mailbox deeper in.
    private let accountsScript = """
    tell application "Mail"
        set output to ""
        set FS to ASCII character 1
        repeat with a in accounts
            if enabled of a then
                set accountName to (name of a) as text
                set accountID to (id of a) as text
                if accountName is "" or accountName contains FS or accountName contains linefeed or accountName contains return then error "Account name cannot be encoded safely."
                if accountID is "" or accountID contains FS or accountID contains linefeed or accountID contains return then error "Account identity cannot be encoded safely."
                set output to output & accountID & FS & accountName & linefeed
            end if
        end repeat
        return output
    end tell
    """

    // The user's OWN account addresses. Identity ground truth for the profile
    // builder and for every second-person answer: a mailbox is full of other
    // people's names and addresses, and without knowing which addresses are the
    // user's it misattributed a stranger's details to them. Cheap (accounts,
    // not messages), so it rides along with the header sync.
    //
    // Coerced with `as string` under a linefeed delimiter rather than iterated
    // element-by-element. `repeat with e in (email addresses of a)` looks
    // equivalent but is NOT: each loop variable comes back as an unresolved
    // specifier (`item 1 of «class emad» of item 1 of every «class mact»`) that
    // can't coerce to text, so the loop raised -1700 on its FIRST address and
    // the enclosing try swallowed it — this script returned an empty string on
    // every sync, and no account addresses ever reached the backend. Setting
    // the delimiter matters too: the default "" would run an account's multiple
    // addresses together into one unparseable line.
    private let identityScript = """
    tell application "Mail"
        set output to ""
        set oldDelims to AppleScript's text item delimiters
        set AppleScript's text item delimiters to linefeed
        try
            repeat with a in accounts
                if enabled of a then
                    set output to output & ((email addresses of a) as string) & linefeed
                end if
            end repeat
        on error messageText number errorNumber
            set AppleScript's text item delimiters to oldDelims
            error messageText number errorNumber
        end try
        set AppleScript's text item delimiters to oldDelims
        return output
    end tell
    """

    private var rawTimer: Timer?
    private var historyTimer: Timer?
    // Re-entrancy guard: the history scan can take a few minutes on a large
    // mailbox — and now scales with the number of linked accounts — so a
    // stacked/overlapping run (e.g. a slow scan still going when its own next
    // timer tick fires) would mean two concurrent multi-minute AppleScript
    // calls fighting over Mail.app. This just skips the tick instead.
    private var historyInFlight = false
    // Same guard for the header and raw scans, which every Daily Summary press
    // and every cold "check my emails" asks for by way of the backend's sync
    // request. Those requests used to stack: composing one brief published up to
    // four of them (the endpoint's readiness wait, the brief's own, then
    // summarize_emails and summarize_messages each ensuring their source), and
    // every one started another multi-account `tell application "Mail"` walk over
    // the SAME inbox. The backend now asks once per press; this makes a duplicate
    // request free regardless of who sends it.
    private var headersInFlight = false
    private var rawInFlight = false
    // Whether this launch's header read has reached a terminal state yet, and how
    // many scans a caller is currently waiting on. Both exist to keep the history
    // walk out of the way of the reads someone is actually waiting for.
    //
    // Mail serves Apple Events ONE AT A TIME, and the history walk re-queues its
    // next batch the instant the previous one returns — historyCap /
    // historyBatchSize batches per account, each a separate `tell application
    // "Mail"` measured at 18-35s on this machine. That starves everything else.
    // Measured 2026-09-08 on a fresh launch: the header scan issued its second
    // account's call at 12:13:42 and Mail did not serve it until 12:20:02 — six
    // and a half minutes of queueing for about eight seconds of work, with the
    // Daily Summary's readiness gate holding the brief back for all of it. That
    // is what "it takes way too long to read the sources" was.
    private var headersCompleted = false
    private var waitingScans = 0
    private var historyWaitScheduled = false
    private let scanLock = NSLock()
    private let identityCaptureOrder = MailIdentityCaptureOrder()
    // Header enumeration completion hint only. History refreshes native-ID/
    // name pairs before trusting a source; cached names cannot prove identity.
    private var lastAccountNames: [String]?
    // Keyed by native account ID. A replacement snapshot invalidates captured
    // walks at both state commit and request enqueue.
    private let historyState = MailHistoryState()

    /// Claims a scan slot, or false when one of that kind is already running.
    /// Claim and test are one atomic step: two threads asking at once (a timer
    /// tick and a backend sync request) must not both start a scan.
    private func claimScan(_ kind: ScanKind) -> Bool {
        scanLock.lock(); defer { scanLock.unlock() }
        switch kind {
        case .headers:
            if headersInFlight { return false }
            headersInFlight = true
        case .raw:
            if rawInFlight { return false }
            rawInFlight = true
        }
        waitingScans += 1
        return true
    }

    private func releaseScan(_ kind: ScanKind) {
        scanLock.lock(); defer { scanLock.unlock() }
        switch kind {
        case .headers: headersInFlight = false
        case .raw: rawInFlight = false
        }
        waitingScans = max(0, waitingScans - 1)
    }

    private enum ScanKind { case headers, raw }

    /// True while a header or raw read is outstanding. The history walk checks
    /// this between batches and yields Mail's one channel.
    private var scanWaiting: Bool {
        scanLock.lock(); defer { scanLock.unlock() }
        return waitingScans > 0
    }

    private func markHeadersCompleted() {
        scanLock.lock(); headersCompleted = true; scanLock.unlock()
    }

    private var headersDone: Bool {
        scanLock.lock(); defer { scanLock.unlock() }
        return headersCompleted
    }

    private func setLastAccountNames(_ names: [String]?) {
        scanLock.lock(); lastAccountNames = names; scanLock.unlock()
    }

    // MARK: - Helpers

    // `tell application "Mail"` auto-launches Mail if it isn't running —
    // every scan below checks this FIRST so a cold Harbor launch never pops
    // Mail open on its own. Sync just sits out that tick (existing cache is
    // left alone) until the user opens Mail themselves; the next timer tick
    // picks it up. Bundle ID, not app name, since Mail's display name can be
    // localized.
    /// Mail is open AND macOS already lets Harbor script it. Otherwise (Automation undecided, refused,
    /// or granted to an older build) every read goes to the on-disk index, which Full Disk Access
    /// covers: while Mail runs it is fetching into that index, so the read counts as live
    /// ("mail_fetch"). Scripting is never attempted without an Allow, so nothing is asked.
    private func isMailRunning() -> Bool {
        mailAppOpen() && Self.automationAllowed("com.apple.mail")
    }

    /// Mail is open, the Mac is online, and Mail's index (or -wal) has been written since it
    /// launched. An open Mail that is offline or signed out never fetches, so it must not vouch
    /// for the read.
    private func mailFetchIsLive() -> Bool {
        guard let app = NSWorkspace.shared.runningApplications.first(where: { $0.bundleIdentifier == "com.apple.mail" })
        else { return false }
        let last = dbReader.indexFiles().compactMap {
            (try? FileManager.default.attributesOfItem(atPath: $0))?[.modificationDate] as? Date
        }.max()
        recacheLock.lock()
        let isOnline = online
        recacheLock.unlock()
        return MailRecache.indexReadIsLive(launchDate: app.launchDate, lastIndexChange: last, online: isOnline)
    }

    private func mailAppOpen() -> Bool {
        NSWorkspace.shared.runningApplications.contains { $0.bundleIdentifier == "com.apple.mail" }
    }

    /// Whether macOS has an answer about Harbor scripting this app. A scripted
    /// read while it has none makes macOS ask, and Harbor never asks on its own
    /// (Permissions.swift): until the person clicks Allow in setup, the read
    /// goes to the on-disk copy as if the app were closed. Never asks (`false`).
    static func automationDecided(_ bundleID: String) -> Bool {
        var target = AEAddressDesc()
        let created = bundleID.withCString { pointer in
            AECreateDesc(DescType(typeApplicationBundleID), pointer, strlen(pointer), &target)
        }
        guard created == noErr else { return false }
        defer { AEDisposeDesc(&target) }
        let status = AEDeterminePermissionToAutomateTarget(&target, AEEventClass(typeWildCard),
                                                           AEEventID(typeWildCard), false)
        return status != OSStatus(errAEEventWouldRequireUserConsent)
    }


    /// Run a script, returning its string result, or nil (with the error code)
    /// when it failed. Every scan below goes through this so a failure is
    /// always distinguishable from a legitimately empty result — posting an
    /// empty string on failure would wipe a good cache.
    private func run(_ source: String, tag: String = "?") -> (text: String?, code: Int) {
        logMailCall(source, tag: tag)
        guard let s = NSAppleScript(source: source) else { return (nil, 0) }
        var err: NSDictionary?
        let result = s.executeAndReturnError(&err)
        if let err {
            return (nil, (err[NSAppleScript.errorNumber] as? Int) ?? 0)
        }
        return (result.stringValue ?? "", 0)
    }

    /// Opt-in Mail call log (set HARBOR_DEBUG_MAIL_CALLS=1). It used to append
    /// one line per Apple Event unconditionally and grew without limit; it is
    /// now off by default and stops growing at 256 KB. Nothing here deletes or
    /// rewrites an existing log — clear it by hand to collect a fresh one.
    private static let debugMailCalls = ProcessInfo.processInfo.environment["HARBOR_DEBUG_MAIL_CALLS"] == "1"
    private static let debugMailCallsLimit: UInt64 = 256 * 1024

    private func logMailCall(_ source: String, tag: String) {
        guard Self.debugMailCalls else { return }
        let line = "[\(Date())] MailReader.run() tag=\(tag) wasMailRunning=\(isMailRunning()) snippet=\(source.prefix(30).replacingOccurrences(of: "\n", with: " "))\n"
        let logPath = (NSHomeDirectory() as NSString).appendingPathComponent(".moe/cache/_debug_mail_calls.log")
        guard let data = line.data(using: .utf8) else { return }
        let fm = FileManager.default
        if let size = (try? fm.attributesOfItem(atPath: logPath))?[.size] as? UInt64,
           size >= Self.debugMailCallsLimit {
            return
        }
        if let fh = FileHandle(forWritingAtPath: logPath) {
            fh.seekToEndOfFile(); fh.write(data); fh.closeFile()
        } else {
            fm.createFile(atPath: logPath, contents: data)
        }
    }

    private typealias AccountEnumeration = AccountLabelCache.Enumeration

    private struct AccountTarget {
        let id: String
        let label: String
    }

    /// Current enabled IDs and captured display labels. Only recent display
    /// headers retain a unified-inbox fallback when enumeration is unavailable;
    /// body coverage and retained history always require a valid inventory.
    private func accountNames() -> AccountEnumeration {
        accountInventory().0
    }

    private func accountInventory() -> (AccountEnumeration, Int) {
        let (text, code) = run(accountsScript, tag: "accounts")
        let enumeration = AccountLabelCache.enumeration(text)
        if case .accounts(let accounts) = enumeration {
            historyState.observe(accounts)
            if accounts.isEmpty { AccountLabelCache.learn(accounts: accounts) }
        } else {
            historyState.observe(nil)
        }
        return (enumeration, code)
    }

    /// Leading epoch-seconds field of a scan line. AppleScript emits these in
    /// scientific notation ("1.785958494E+9"), which Double parses directly.
    private func epoch(_ field: Substring) -> Double {
        Double(field.trimmingCharacters(in: .whitespaces)) ?? 0
    }

    private func headerEpoch(_ line: Substring) -> Double {
        if line.hasPrefix("H2\u{01}") {
            let fields = line.split(separator: "\u{01}", maxSplits: 2)
            return fields.count > 1 ? epoch(fields[1]) : 0
        }
        return epoch(line.split(separator: "|", maxSplits: 1)[0])
    }

    /// Merge per-account header chunks into
    /// one newest-first stream. Sorting is REQUIRED, not cosmetic: the backend's
    /// `summarize_inbox_recent` takes the first N lines as "the most recent
    /// messages", so simply concatenating accounts would make the newest N mean
    /// "the newest N of whichever account happened to be scanned first".
    /// Each row's epoch is moved from the script's local wall clock to Unix time here.
    private func mergeHeaderChunks(_ chunks: [String]) -> String {
        let lines = chunks
            .flatMap { $0.split(separator: "\n", omittingEmptySubsequences: true) }
            .filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
            .map { Substring(HistoryMerge.unixEpochLine(String($0))) }
        guard !lines.isEmpty else { return "" }
        let sorted = lines.sorted { headerEpoch($0) > headerEpoch($1) }
        return sorted.joined(separator: "\n") + "\n"
    }

    private func incompleteMarker(account: AccountTarget?, accountID: String = "",
                                  reason: String) -> String {
        let label = account?.label ?? "Mail"
        let safeLabel = label.contains("\u{01}") || label.contains("\n") || label.contains("\r") ? "Mail" : label
        let key = account?.id ?? (accountID.isEmpty ? "*" : accountID)
        let safeKey = key.contains("\u{01}") || key.contains("\n") || key.contains("\r") ? "" : key
        return ["C3", safeLabel, safeKey, reason].joined(separator: "\u{01}")
    }

    /// Same merge for raw records, which are RS-separated with FS-separated
    /// fields rather than one-per-line, and the same move to Unix time.
    private func mergeRawChunks(_ chunks: [String]) -> String {
        let RS = "\u{02}", FS = "\u{01}"
        let records = chunks
            .flatMap { $0.components(separatedBy: RS) }
            .filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
            .map { HistoryMerge.unixEpochRecord($0) }
        guard !records.isEmpty else { return "" }
        let sorted = records.sorted {
            epoch(Substring($0.components(separatedBy: FS)[0]))
                > epoch(Substring($1.components(separatedBy: FS)[0]))
        }
        return sorted.joined(separator: RS) + RS
    }

    // MARK: - Lifecycle

    func start() {
        observeMailApp()
        sync()
        syncRaw()
        // Beat the backend-startup race, then settle into a 5-min cadence for
        // headers (cheap, needed for accurate day-summaries). Raw content gets
        // the SAME warm-up retries — not just the one immediate call above —
        // because on a cold launch Mail.app may not be running yet, or the
        // Automation permission dialog may not be dismissed yet, so that first
        // attempt can silently fail. Headers recover on their next 5-min tick
        // regardless; raw content's own tick is 15 minutes away, so without
        // these retries a failed cold start left it empty until then — these
        // warm-up attempts close that gap immediately instead of waiting out
        // the full interval.
        for d in [3.0, 8.0, 15.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + d) { [weak self] in
                self?.sync()
                self?.syncRaw()
            }
        }
        // The history scan gets its OWN single warm-up attempt, not the fast
        // ramp above — it can take a few minutes, so firing it 3 times in
        // quick succession (like the cheap scans above) would risk stacking
        // multiple long-running AppleScript calls against Mail.app at once.
        DispatchQueue.main.asyncAfter(deadline: .now() + 10.0) { [weak self] in
            self?.syncHistory()
        }
        DispatchQueue.main.async { [weak self] in
            self?.timer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { _ in
                self?.sync()
            }
            // Raw content (full addresses + body — real PII) syncs every 15
            // minutes. This costs no meaningful disk storage: the backend
            // cache is in-memory only and each sync REPLACES it wholesale
            // (service/tools/email_tools.py's cache_raw_emails), never
            // appends — so nothing accumulates regardless of frequency. The
            // backend's cache TTL is separate (see _RAW_TTL_SECONDS) and now
            // set to a week, well past this interval, so the cache should
            // rarely go cold between syncs.
            self?.rawTimer = Timer.scheduledTimer(withTimeInterval: 900, repeats: true) { _ in
                self?.syncRaw()
            }
            // History is a multi-minute scan on a large mailbox, so it gets a
            // much slower cadence than the 5-min recent one — "up to two years
            // old" doesn't need near-real-time freshness the way "today's
            // mail" does.
            self?.historyTimer = Timer.scheduledTimer(withTimeInterval: 1800, repeats: true) { _ in
                self?.syncHistory()
            }
        }
    }

    // MARK: - Opening Mail when Google isn't covering it (MailRecache)

    private let recacheLock = NSLock()
    private var lastMailRead: Date?
    /// The last read through Mail.app itself. The on-disk index can't vouch for a Google
    /// account Harbor couldn't check (MailRecache), so it is kept apart from lastMailRead.
    private var lastLiveMailRead: Date?
    private var openedMail: NSRunningApplication?
    private var harborAskedMailToQuit = false
    private var personTouchedMail = false
    private var userQuitMailAt: Date?
    private var recacheRunning = false
    private var keptRetryScheduled = false
    private var mailObservers: [NSObjectProtocol] = []
    /// The network path (NWPathMonitor); guarded by recacheLock. Assumed online until it reports.
    private var online = true
    private let pathMonitor = NWPathMonitor()
    private static let openedAtKey = "harbor.mail.recacheOpenedAt"
    /// Posted when Brief opens, so a stale mail cache is read then too.
    static let briefOpened = Notification.Name("harbor.briefOpenedForMail")

    private func noteMailRead(live: Bool) {
        recacheLock.lock()
        lastMailRead = Date()
        if live { lastLiveMailRead = lastMailRead }
        recacheLock.unlock()
    }

    /// Who quits Mail, and whether the person brings forward a Mail Harbor opened. Also the network
    /// coming back and the Mac waking, so a Mail skipped while offline is read soon after.
    private func observeMailApp() {
        guard mailObservers.isEmpty else { return }
        let center = NSWorkspace.shared.notificationCenter
        pathMonitor.pathUpdateHandler = { [weak self] path in
            guard let self else { return }
            let nowOnline = path.status == .satisfied
            self.recacheLock.lock()
            let cameBack = nowOnline && !self.online
            self.online = nowOnline
            self.recacheLock.unlock()
            // Give the connection a moment to settle before Mail fetches over it.
            if cameBack { DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in self?.sync() } }
        }
        pathMonitor.start(queue: DispatchQueue(label: "harbor.mail.path", qos: .utility))
        mailObservers.append(center.addObserver(forName: NSWorkspace.didWakeNotification,
                                                object: nil, queue: nil) { [weak self] _ in
            // Wi-Fi often rejoins a few seconds after wake; the path handler covers a slower rejoin.
            DispatchQueue.main.asyncAfter(deadline: .now() + 20) { [weak self] in self?.sync() }
        })
        func isMail(_ note: Notification) -> NSRunningApplication? {
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
            return app?.bundleIdentifier == "com.apple.mail" ? app : nil
        }
        mailObservers.append(center.addObserver(forName: NSWorkspace.didTerminateApplicationNotification,
                                                object: nil, queue: nil) { [weak self] note in
            guard let self, isMail(note) != nil else { return }
            self.recacheLock.lock()
            if MailRecache.quitWasPerson(harborAskedToQuit: self.harborAskedMailToQuit) { self.userQuitMailAt = Date() }
            self.harborAskedMailToQuit = false
            self.openedMail = nil
            self.recacheLock.unlock()
        })
        mailObservers.append(center.addObserver(forName: NSWorkspace.didActivateApplicationNotification,
                                                object: nil, queue: nil) { [weak self] note in
            guard let self, let app = isMail(note) else { return }
            self.recacheLock.lock()
            if self.openedMail?.processIdentifier == app.processIdentifier { self.personTouchedMail = true }
            self.recacheLock.unlock()
        })
        mailObservers.append(NotificationCenter.default.addObserver(forName: Self.briefOpened, object: nil,
                                                                    queue: nil) { [weak self] _ in
            guard let self else { return }
            self.recacheLock.lock()
            let last = self.lastMailRead
            self.recacheLock.unlock()
            if last.map({ Date().timeIntervalSince($0) >= MailRecache.staleAfter }) ?? true { self.sync() }
        })
    }

    /// macOS already lets Harbor script this app. Undecided or refused is false, and nothing is asked.
    static func automationAllowed(_ bundleID: String) -> Bool {
        let status = automationStatus(bundleID)
        let key = MailAutomation.rememberedKey + "." + bundleID
        let remembered = UserDefaults.standard.object(forKey: key) as? Bool
        let verdict = MailAutomation.verdict(status: status, remembered: remembered)
        if let remember = verdict.remember, remember != remembered {
            UserDefaults.standard.set(remember, forKey: key)
        }
        return verdict.allowed
    }

    /// macOS's raw answer, never asking: 0 allowed, -600 not running, -1743 refused, -1744 undecided.
    static func automationStatus(_ bundleID: String) -> Int32 {
        var target = AEAddressDesc()
        let created = bundleID.withCString { pointer in
            AECreateDesc(DescType(typeApplicationBundleID), pointer, strlen(pointer), &target)
        }
        guard created == noErr else { return Int32(created) }
        defer { AEDisposeDesc(&target) }
        return AEDeterminePermissionToAutomateTarget(&target, AEEventClass(typeWildCard),
                                                     AEEventID(typeWildCard), false)
    }

    /// Now is outside the person's working hours (GET /assistant/hours); false when the service
    /// doesn't answer, so Mail keeps the 30-minute pace.
    private static func offHours(now: Date) async -> Bool {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/hours"))
        req.timeoutInterval = 5
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let working = json["working"] as? [String: Any],
              let start = working["start_minute"] as? Int, let end = working["end_minute"] as? Int,
              let days = working["days"] as? [Int] else { return false }
        let parts = Calendar.current.dateComponents([.hour, .minute, .weekday], from: now)
        guard let hour = parts.hour, let minute = parts.minute, let weekday = parts.weekday else { return false }
        // Calendar's weekday is 1 = Sunday; the service's is 0 = Monday.
        return MailRecache.offHours(start: start, end: end, days: Set(days), minute: hour * 60 + minute,
                                    weekday: (weekday + 5) % 7)
    }

    /// Google's mail accounts, as the service reports them, and the accounts Mail holds (the
    /// service's `mail_accounts` plus the names Harbor learned from Mail, each with the address
    /// macOS signed it in with), so a Mail account beside Gmail is known to be uncovered.
    /// nil when the service didn't answer: that says nothing about Google, so it must not read
    /// as "no Google account" and open Mail (at every launch, before the service is up).
    static func gmailAccounts() async -> (google: [MailRecache.GmailAccount], mail: [MailRecache.MailAccount])? {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/gmail/status"))
        req.timeoutInterval = 5
        guard let (data, response) = try? await URLSession.shared.data(for: req),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let json = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else { return nil }
        let rows = json["accounts"] as? [[String: Any]] ?? []
        let google: [MailRecache.GmailAccount] = rows.compactMap { row in
            guard let account = GoogleStatus.Account.parse(row) else { return nil }
            // The person's pick first; `inferred_native_id` only from a service that reports it.
            let picked = row["mail_account_id"] as? String ?? ""
            return MailRecache.GmailAccount(connected: account.state == .connected, lastSync: account.lastSync,
                                            email: account.id,
                                            mailAccountID: picked.isEmpty ? row["inferred_native_id"] as? String ?? "" : picked)
        }
        var names: [String: String] = AccountLabelCache.stored()
        for row in json["mail_accounts"] as? [[String: Any]] ?? [] {
            if let id = row["id"] as? String, !id.isEmpty { names[id] = row["name"] as? String ?? names[id] ?? "" }
        }
        let addresses = MailAccountAddresses.read()
        let mail = names.map { MailRecache.MailAccount(id: $0.key, name: $0.value, address: addresses[$0.key] ?? "") }
        return (google, mail)
    }

    /// Step (c), or today's report. Runs off the scan that found Mail unreadable, or (with
    /// `failure` nil) off an index read that worked: the index result stands, and Mail is opened
    /// hidden only when no live read is fresh, so Mail fetches what arrived since it last ran.
    private func considerOpeningMail(failure: (kind: String, reason: String)?) {
        Task.detached(priority: .utility) { [weak self] in
            guard let self else { return }
            let now = Date()
            guard let found = await Self.gmailAccounts() else {
                // The service isn't answering yet: decide on a later tick.
                if let failure { self.reportClosedFailure(failure) }
                return
            }
            let accounts = found.google, mailAccounts = found.mail
            let covers = MailRecache.gmailCovers(accounts, now: now)
            let unchecked = MailRecache.gmailLeavesUnchecked(accounts, now: now)
            let uncovered = MailRecache.mailHoldsUncovered(mailAccounts, google: accounts)
            let offHours = await Self.offHours(now: now)
            self.recacheLock.lock()
            let facts = MailRecache.Facts(
                mailOpen: self.mailAppOpen(), indexRead: failure == nil,
                automationAllowed: Self.automationAllowed("com.apple.mail"), gmailCovers: covers,
                gmailUnchecked: unchecked, mailUncovered: uncovered,
                mailInstalled: NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.mail") != nil,
                lastRead: self.lastMailRead,
                lastLiveRead: self.lastLiveMailRead,
                lastOpenedByHarbor: UserDefaults.standard.object(forKey: Self.openedAtKey) as? Date,
                userQuitAt: self.userQuitMailAt, offHours: offHours, online: self.online)
            let route = MailRecache.route(facts, now: now)
            let go = route == .openMail && !self.recacheRunning
            if go { self.recacheRunning = true }
            self.recacheLock.unlock()
            guard go else {
                if let failure { self.reportClosedFailure(failure, offHours: offHours) }
                return
            }
            NSLog(unchecked ? "Harbor: opening Mail hidden because a Google sign-in can't be checked"
                  : covers && uncovered ? "Harbor: opening Mail hidden for its accounts Google doesn't cover"
                  : "Harbor: opening Mail hidden so it fetches new mail (its index only moves while Mail runs)")
            await self.openMailAndRead(failure: failure)
            self.recacheLock.lock(); self.recacheRunning = false; self.recacheLock.unlock()
        }
    }

    private func closedReadFailure() -> (kind: String, reason: String) { dbReader.closedReadFailure() }

    /// Posts a closed-Mail failure, unless it is transient and a recent good read still stands (or
    /// Harbor is deliberately not opening Mail off-hours): then the last read is kept and the next
    /// one comes sooner.
    private func reportClosedFailure(_ failure: (kind: String, reason: String), offHours: Bool = false) {
        recacheLock.lock()
        let last = lastMailRead
        recacheLock.unlock()
        guard MailRecache.reportsClosedFailure(kind: failure.kind, lastGoodRead: last, now: Date(),
                                               offHours: offHours) else {
            NSLog("Harbor: kept the last good mail read after a transient failure (not reported)")
            markHeadersCompleted()
            recacheLock.lock()
            let schedule = !keptRetryScheduled
            keptRetryScheduled = true
            recacheLock.unlock()
            if schedule {
                DispatchQueue.main.asyncAfter(deadline: .now() + MailRecache.keptReadRetryAfter) { [weak self] in
                    guard let self else { return }
                    self.recacheLock.lock(); self.keptRetryScheduled = false; self.recacheLock.unlock()
                    self.sync()
                }
            }
            return
        }
        postDiagnostic(available: false, reason: failure.reason, kind: failure.kind)
    }

    private func postReadingMail() {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/emails")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["diagnostics": [
            "available": true, "syncing": true, "reason": MailRecache.readingNote,
            "reason_kind": MailRecache.readingKind]])
        URLSession.shared.dataTask(with: req).resume()
    }

    /// Ends "Reading Mail…" when the Mail Harbor opened after a good index read gave no read of
    /// its own (it never answered, or quit first): that index read stands, so its diagnostics
    /// are posted again instead of leaving Email "syncing" until the next tick.
    private func clearReadingMail() {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/emails")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["diagnostics": [
            "available": true, "syncing": false, "reason": "", "read_source": "local_index"]])
        URLSession.shared.dataTask(with: req).resume()
    }

    /// Opens Mail hidden (setup's launchHidden: no activation, not in recent items), waits until
    /// it answers, runs the header, raw and history reads, then quits it politely if allowed.
    private func openMailAndRead(failure: (kind: String, reason: String)?) async {
        guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.mail"),
              !mailAppOpen() else {
            if let failure { reportClosedFailure(failure) }
            return
        }
        let config = NSWorkspace.OpenConfiguration()
        config.activates = false
        config.hides = true
        config.addsToRecentItems = false
        let askedAt = Date()
        guard let app = try? await NSWorkspace.shared.openApplication(at: url, configuration: config) else {
            if let failure { reportClosedFailure(failure) }
            return
        }
        // openApplication returns the running Mail even when the person launched it between the
        // check above and this call: only a Mail that started at/after the ask is Harbor's to quit.
        let ownLaunch = MailRecache.launchWasHarborsOwn(launchDate: app.launchDate, askedAt: askedAt.addingTimeInterval(-1),
                                                      wasRunningBefore: false)
        if ownLaunch { UserDefaults.standard.set(Date(), forKey: Self.openedAtKey) }
        recacheLock.lock()
        openedMail = ownLaunch ? app : nil
        personTouchedMail = false
        recacheLock.unlock()
        postReadingMail()
        NSLog("Harbor: opened Mail hidden to read it (Google isn't covering mail)")

        // Wait until Mail answers a script (only when Harbor may script it).
        let answerBy = Date().addingTimeInterval(MailRecache.answerTimeout)
        var answered = false
        // Right after launch Mail may not answer Apple events yet (macOS says "not running"):
        // that is a wait, not a refusal, or the reads below would be skipped.
        waiting: while Date() < answerBy && !app.isTerminated {
            switch MailAutomation.whileStarting(status: Self.automationStatus("com.apple.mail")) {
            case .stop: break waiting
            case .wait: break
            case .script:
                if run("tell application id \"com.apple.mail\" to count of accounts", tag: "recache-ready").text != nil {
                    answered = true
                    break waiting
                }
            }
            try? await Task.sleep(nanoseconds: 2_000_000_000)
        }
        guard Self.automationAllowed("com.apple.mail") else {
            // No Automation: Mail fetches on launch into its index, which Full Disk Access reads.
            await waitForIndexToSettle(app)
            if !app.isTerminated { await readIndexWhileMailRuns() }
            else if let failure { reportClosedFailure(failure) } else { clearReadingMail() }
            quitMailIfHarborOpenedIt(app)
            return
        }
        if answered {
            await waitForMailToFetch(app)
            sync()
            syncRaw()
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            syncHistory()
            // Until every read is done (twice in a row, so a history retry isn't missed).
            let doneBy = Date().addingTimeInterval(MailRecache.recacheTimeout)
            var quiet = 0
            while Date() < doneBy && quiet < 2 && !app.isTerminated {
                try? await Task.sleep(nanoseconds: 10_000_000_000)
                scanLock.lock()
                let busy = headersInFlight || rawInFlight || historyInFlight || historyWaitScheduled
                scanLock.unlock()
                quiet = busy ? 0 : quiet + 1
            }
        } else {
            if let failure { reportClosedFailure(failure) } else { clearReadingMail() }
        }
        quitMailIfHarborOpenedIt(app)
    }

    /// Asks a Mail Harbor opened to check for new mail, then waits until its background activity
    /// (fetching) has settled, or MailRecache.fetchTimeout, so the reads see what just arrived.
    private func waitForMailToFetch(_ app: NSRunningApplication) async {
        _ = run("tell application id \"com.apple.mail\" to check for new mail", tag: "recache-check")
        try? await Task.sleep(nanoseconds: 3_000_000_000)
        let doneBy = Date().addingTimeInterval(MailRecache.fetchTimeout)
        var polls: [Int?] = []
        while Date() < doneBy && !app.isTerminated {
            let text = run("tell application id \"com.apple.mail\" to background activity count", tag: "recache-fetch").text
            polls.append(text.flatMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) })
            if MailRecache.fetchWaitOver(polls) { return }
            try? await Task.sleep(nanoseconds: 3_000_000_000)
        }
        NSLog("Harbor: Mail was still fetching after \(Int(MailRecache.fetchTimeout / 60)) min; reading what it has")
    }

    /// Without Automation: waits until Mail has stopped writing its index (it fetches on launch),
    /// at least MailRecache.indexMinWait, at most fetchTimeout.
    private func waitForIndexToSettle(_ app: NSRunningApplication) async {
        let openedAt = Date()
        let files = dbReader.indexFiles()
        func lastChange() -> Date {
            files.compactMap { (try? FileManager.default.attributesOfItem(atPath: $0))?[.modificationDate] as? Date }
                .max() ?? .distantPast
        }
        while !app.isTerminated && Date().timeIntervalSince(openedAt) < MailRecache.fetchTimeout {
            try? await Task.sleep(nanoseconds: 5_000_000_000)
            if MailRecache.indexSettled(openedAt: openedAt, lastChange: lastChange(), now: Date()) { return }
        }
    }

    /// One index read while the Mail Harbor opened is still running (so it counts as live), then
    /// waits for that read to finish.
    private func readIndexWhileMailRuns() async {
        sync()
        let doneBy = Date().addingTimeInterval(120)
        repeat {
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            scanLock.lock(); let busy = headersInFlight; scanLock.unlock()
            if !busy { return }
        } while Date() < doneBy
    }

    /// Quits a Mail Harbor opened, politely (`terminate`, never forced), unless the person has since
    /// brought it forward, unhidden it or opened a window.
    private func quitMailIfHarborOpenedIt(_ app: NSRunningApplication) {
        guard !app.isTerminated else { return }
        recacheLock.lock()
        let opened = openedMail?.processIdentifier == app.processIdentifier
        let touched = personTouchedMail
        recacheLock.unlock()
        let windows = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
                       as? [[String: Any]] ?? []).filter {
            ($0[kCGWindowOwnerPID as String] as? Int32) == app.processIdentifier
                && ($0[kCGWindowLayer as String] as? Int) == 0
        }.count
        guard MailRecache.quitsAfterReading(openedByHarbor: opened, isHidden: app.isHidden, isActive: app.isActive,
                                            personTouched: touched, visibleWindows: windows) else {
            NSLog("Harbor: left Mail open (the person is using it)")
            recacheLock.lock(); openedMail = nil; recacheLock.unlock()
            return
        }
        recacheLock.lock(); harborAskedMailToQuit = true; recacheLock.unlock()
        if !app.terminate() {
            recacheLock.lock(); harborAskedMailToQuit = false; recacheLock.unlock()
        }
    }

    // MARK: - Scans

    func sync() {
        // A scan already running will post its result to the same place, so a
        // second request for it is satisfied by waiting rather than by scanning
        // the inbox twice (see claimScan).
        guard claimScan(.headers) else { return }
        // Suspend daily-email eligibility before any native account/header read.
        beginIdentityCapture(retrySuperseded: true, lane: "headers",
                             retry: { [weak self] in self?.sync() }) { [weak self] capture in
            guard let self else { return }
            guard let capture else {
                // Do not observe account changes without first fencing delivery.
                self.releaseScan(.headers)
                return
            }
            // NSAppleScript is synchronous and can be slow — run off the main thread.
            DispatchQueue.global(qos: .utility).async { [weak self] in
                defer { self?.releaseScan(.headers) }
                guard let self else { return }
                var identityMayRead = false
                var identityKnownEmpty = false
                defer { self.syncIdentity(capture: capture, readAccounts: identityMayRead, knownEmpty: identityKnownEmpty) }
                // Mail isn't open — rather than launching it just to answer "what's
                // in the inbox", read straight from its on-disk index instead. No
                // AppleScript, no auto-launch, and (being a plain indexed SQL scan)
                // considerably faster than the batched history walk this replaces
                // for this tick. See MailDBReader.
                guard self.isMailRunning() else {
                    let captured = self.historyState.capture()
                    // A stale index cannot reintroduce disabled-account rows after
                    // this process observed zero enabled accounts. Unknown later
                    // metadata preserves that boundary until a known nonempty scan.
                    // Mail running (unscriptable) is fetching into the index: a live read.
                    let live = self.mailFetchIsLive()
                    if captured.lastKnownEmpty {
                        self.postEmptyAccounts(readSource: live ? "mail_fetch" : "local_index")
                        return
                    }
                    let generation = captured.generation
                    var indexRead = self.dbReader.readHeadersAndHistory()
                    var closedFailure: (kind: String, reason: String)?
                    if indexRead == nil {
                        closedFailure = self.closedReadFailure()
                        // No permission cause: a lock or a busy index. Try again before reporting.
                        for delay in MailRecache.closedRetryDelays where closedFailure?.kind == "" {
                            Thread.sleep(forTimeInterval: delay)
                            indexRead = self.dbReader.readHeadersAndHistory()
                            if indexRead != nil { break }
                            closedFailure = self.closedReadFailure()
                        }
                    }
                    if let (headers, history) = indexRead {
                        // A completed read is complete even for an empty or old
                        // index. File modification time cannot tell us whether a
                        // provider sync is running (a quiet inbox may not change).
                        // Report the local-only limitation separately; otherwise
                        // this read-only path can leave Email "syncing" forever.
                        // Headers and their readiness diagnostic must be one atomic
                        // backend update. Separate fire-and-forget requests could
                        // arrive in either order, letting Daily Summary observe
                        // "sync complete" while it still held the restored cache.
                        // This history replaces whatever an AppleScript walk
                        // last posted, so the next walk must not stitch onto it.
                        self.post(headers: headers, available: true, reason: "",
                                  readSource: live ? "mail_fetch" : "local_index", history: history,
                                  historyGeneration: generation,
                                  folders: self.dbReader.readFolderHeadersAndMarks(),
                                  junk: self.dbReader.readJunkHeaders())
                        // The index holds only what Mail fetched before it closed: open it
                        // hidden for a live read once none is fresh (MailRecache).
                        if !live { self.considerOpeningMail(failure: nil) }
                    } else {
                        let failure = Permissions.unaskedAutomation(
                            app: "Mail", appRunning: self.mailAppOpen(),
                            automationDecided: Self.automationDecided("com.apple.mail"),
                            failure: closedFailure ?? self.dbReader.closedReadFailure())
                        // (c): with Google not covering mail, open Mail hidden and read it, when
                        // Automation is already allowed and it's polite to (MailRecache). Otherwise
                        // today's report of why Mail can't be read.
                        self.considerOpeningMail(failure: failure)
                    }
                    return
                }

                // nil is the display-only fallback for unavailable enumeration.
                // Every enumerated target retains its exact native identity.
                let enumeration = self.accountNames()
                let names: [String]
                let targets: [AccountTarget?]
                switch enumeration {
                case .accounts(let accounts):
                    names = accounts.values.sorted()
                    targets = accounts.sorted { $0.key < $1.key }.map { AccountTarget(id: $0.key, label: $0.value) }
                case .unavailable:
                    names = []
                    targets = [nil]
                case .duplicateLabels:
                    self.setLastAccountNames(nil)
                    self.postDiagnostic(available: false,
                                        reason: "Mail account labels are duplicated. In Mail > Settings > Accounts, rename one of the duplicate account labels so every account name is unique, then refresh Harbor.")
                    return
                }
                if case .accounts(let accounts) = enumeration {
                    AccountLabelCache.learn(accounts: accounts)
                }
                // Published only AFTER learn(), so the history sync never reads
                // the index with names whose labels haven't been learned yet.
                self.setLastAccountNames(enumeration == .unavailable ? nil : names)
                if case .accounts(let accounts) = enumeration, accounts.isEmpty {
                    identityKnownEmpty = true
                    self.postEmptyAccounts(readSource: "mail_app")
                    return
                }

                var chunks: [String] = []
                var lastFailureCode = 0
                var anySucceeded = false
                var allSucceeded = true
                for target in targets {
                    // Re-checked per account, not just at entry: a multi-account
                    // scan is several sequential `tell application "Mail"` calls,
                    // and a manual quit between them would otherwise relaunch
                    // Mail on the next one (same race as syncHistory's batch loop).
                    guard self.isMailRunning() else {
                        self.postDiagnostic(available: false,
                                            reason: "Mail was closed while Harbor was reading it. Harbor reads it again once Mail is open.")
                        return
                    }
                    let (text, code) = self.run(self.headerScript(account: target,
                                                                  limit: self.headerLimit), tag: "headers")
                    guard let text else {
                        allSucceeded = false
                        lastFailureCode = code
                        chunks.append(self.incompleteMarker(account: target, reason: "failed"))
                        continue
                    }
                    anySucceeded = true
                    chunks.append(text)
                }

                // Every account failed — usually Automation not granted
                // (errAEEventNotPermitted, -1743) or Mail not running. Report it so
                // the backend's "no data" message can say WHY instead of always
                // blaming permission. Do NOT post headers (nothing to post, and it
                // must not wipe the existing cache). A PARTIAL failure (one account
                // unreadable, another fine) still counts as available: mail is
                // flowing, and claiming otherwise would send the user to a
                // permission screen that isn't the problem.
                guard anySucceeded else {
                    let failure = Self.scriptFailure(code: lastFailureCode)
                    self.postDiagnostic(available: false, reason: failure.reason, kind: failure.kind)
                    return
                }
                // Unread mail a Mail rule filed in another folder, from Mail's index
                // (Full Disk Access; nil without it), and unread Junk the service sifts
                // for senders the person knows. Only the accounts Mail has enabled.
                var folders: String?
                var junk: String?
                if case .accounts(let accounts) = enumeration {
                    folders = self.dbReader.readFolderHeadersAndMarks(accounts: Set(accounts.keys))
                    junk = self.dbReader.readJunkHeaders(accounts: Set(accounts.keys))
                }
                // Ran fine — permission is OK even if the inbox scan was empty.
                self.post(headers: self.mergeHeaderChunks(chunks),
                          available: true, reason: "", readSource: "mail_app", folders: folders,
                          junk: junk)
                identityMayRead = allSucceeded && enumeration != .unavailable
            }
        }
    }

    /// `retry` re-runs the scan when the backend isn't listening yet (a cold
    /// launch or a backend restart), on scheduleBackendRetry's short schedule,
    /// instead of leaving Email empty until the next 5- or 15-minute tick.
    private func beginIdentityCapture(retrySuperseded: Bool = false, deadline: Date? = nil,
                                      lane: String = "", retry: (() -> Void)? = nil,
                                      completion: @escaping ((String, Int)?) -> Void) {
        // A server-issued generation fences delayed terminal results and binds
        // freshness to when the native scan was requested, including failures.
        let deadline = deadline ?? Date().addingTimeInterval(8)
        let remaining = deadline.timeIntervalSinceNow
        guard remaining > 0 else { completion(nil); return }
        let request = identityCaptureOrder.begin()
        var begin = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/today/workspace/email/identity/begin"))
        begin.httpMethod = "POST"
        begin.timeoutInterval = min(8, remaining)
        URLSession.shared.dataTask(with: begin) { [weak self] data, response, error in
            if let self, let retry {
                if error == nil { self.backendReached(lane) }
                else if Self.backendUnreachable(error) { self.scheduleBackendRetry(lane, retry) }
            }
            guard let self, error == nil, deadline.timeIntervalSinceNow > 0,
                  let data, let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
                  let capture = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  let session = capture["session"] as? String, (20...100).contains(session.unicodeScalars.count),
                  let number = capture["generation"] as? NSNumber,
                  CFGetTypeID(number) != CFBooleanGetTypeID(),
                  !["f", "d"].contains(String(cString: number.objCType)),
                  let generation = capture["generation"] as? Int, generation > 0 else {
                completion(nil)
                return
            }
            guard self.identityCaptureOrder.accept(session: session, generation: generation, request: request) else {
                // One reacquisition within the same header claim and deadline
                // avoids losing launch readiness to an out-of-order raw ACK.
                if retrySuperseded && self.identityCaptureOrder.isSuperseded(session: session, generation: generation) {
                    self.beginIdentityCapture(deadline: deadline, completion: completion)
                } else {
                    completion(nil)
                }
                return
            }
            completion((session, generation))
        }.resume()
    }

    private func syncIdentity(capture: (String, Int)?, readAccounts: Bool, knownEmpty: Bool) {
        guard let (session, generation) = capture else { return }
        // Every terminal scan settles the capture. Unknown/partial inventory,
        // failed headers and closed Mail revoke eligibility without AppleScript.
        // The re-check also prevents an identity read from launching closed Mail.
        let text = knownEmpty ? "" : (readAccounts && isMailRunning() ? run(identityScript, tag: "identity").0 : nil)
        let rows = (text ?? "").split(separator: "\n").map { $0.trimmingCharacters(in: .whitespaces) }
        let emails = rows.filter { $0.contains("@") }
        let complete = text != nil && rows.count == emails.count
        let receipt: [String: Any] = ["session": session, "generation": generation,
            "addresses": complete ? emails : [], "available": complete, "complete": complete]
        var fresh = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/today/workspace/email/identity"))
        fresh.httpMethod = "POST"
        fresh.timeoutInterval = 8
        fresh.setValue("application/json", forHTTPHeaderField: "Content-Type")
        fresh.httpBody = try? JSONSerialization.data(withJSONObject: receipt)
        URLSession.shared.dataTask(with: fresh).resume()
        // Preserve attribution publication only from a complete nonempty read.
        // This legacy cache never authorizes recurring self-email.
        guard complete, !emails.isEmpty else { return }
        var legacy = URLRequest(url: HarborClient.baseURL.appendingPathComponent("assistant/sync/emails"))
        legacy.httpMethod = "POST"
        legacy.setValue("application/json", forHTTPHeaderField: "Content-Type")
        legacy.httpBody = try? JSONSerialization.data(withJSONObject: ["identity_emails": emails])
        URLSession.shared.dataTask(with: legacy).resume()
    }

    func syncRaw() {
        // Same coalescing as sync(): the raw body scan is the more expensive of
        // the two, and `sync_emails_now` asks for both.
        guard claimScan(.raw) else { return }
        beginIdentityCapture(lane: "raw", retry: { [weak self] in self?.syncRaw() }) { [weak self] capture in
            guard let self else { return }
            guard let capture else {
                self.releaseScan(.raw)
                return
            }
            DispatchQueue.global(qos: .utility).async { [weak self] in
                defer { self?.releaseScan(.raw) }
                guard let self else { return }
                var identityMayRead = false
                var identityKnownEmpty = false
                defer { self.syncIdentity(capture: capture, readAccounts: identityMayRead, knownEmpty: identityKnownEmpty) }
                guard self.isMailRunning() else {
                    self.post(raw: "", coverage: ["accounts": [String](),
                              "failed_accounts": ["Mail unavailable"], "complete": false,
                              "failure_diagnostics": [["stage": "mail_closed", "code": 0]]])
                    return
                }
                let (enumeration, enumerationCode) = self.accountInventory()
                let names: [String]
                let inventory: [String: String]
                switch enumeration {
                case .accounts(let accounts):
                    names = accounts.keys.sorted()
                    inventory = accounts
                case .unavailable:
                    self.post(raw: "", coverage: ["accounts": [String](),
                              "failed_accounts": ["account enumeration"], "complete": false,
                              "failure_diagnostics": [["stage": "account_inventory", "code": enumerationCode]]])
                    return
                case .duplicateLabels:
                    self.post(raw: "", coverage: ["accounts": [String](),
                              "failed_accounts": ["duplicate account labels"],
                              "failure_reason": "duplicate_account_labels", "complete": false,
                              "failure_diagnostics": [["stage": "duplicate_account_labels", "code": 0]]])
                    return
                }
                if names.isEmpty {
                    identityKnownEmpty = true
                    self.historyState.publishEmptyInventory {
                        self.post(history: "")
                        self.post(raw: "", coverage: ["accounts": [String](),
                                  "failed_accounts": [String](), "version": 2,
                                  "account_inventory": [[String: String]](), "successful_account_ids": [String](),
                                  "failed_account_ids": [String](), "complete": true])
                    }
                    return
                }
                // Content failure is not account loss; settle from a full live
                // address read after this independently fenced inventory observation.
                identityMayRead = true
                let targets = names.map { AccountTarget(id: $0, label: inventory[$0]!) }
                // One cutoff for every account of this scan (MailRawWindow.coversFor).
                let cutoff = Date().timeIntervalSince1970 - MailRawWindow.coversFor

                var chunks: [String] = []
                var succeeded: [String] = []
                var failed: [String] = []
                var failures: [[String: Any]] = []
                // Per account, so the service can use the accounts that completed.
                var statuses: [[String: Any]] = []
                var skippedMessages = 0
                var cutShort = false
                accounts: for (position, target) in targets.enumerated() {
                    // Re-checked per account — same relaunch race as sync()'s loop. The accounts
                    // already read are still posted; the rest are reported as failed.
                    guard self.isMailRunning() else {
                        identityMayRead = false
                        for rest in targets[position...] {
                            failed.append(rest.id)
                            statuses.append(MailRawWindow.accountStatus(id: rest.id, read: 0, skipped: [],
                                                                        failed: true, cutShort: false))
                        }
                        failures.append(["stage": "mail_closed_during_scan", "code": 0])
                        break
                    }
                    var kept: [String] = []
                    var seen: Set<String> = []
                    var skipped: Set<Int> = []
                    var accountCutShort = false
                    var window: (start: Int, count: Int)? = MailRawWindow.firstBatch
                    var batches = 0
                    while let next = window {
                        let start = next.start, count = next.count
                        // Between batches too: a Mail quit mid-window keeps what was read.
                        if batches > 0 && !self.isMailRunning() {
                            identityMayRead = false
                            accountCutShort = true
                            failures.append(["stage": "mail_closed_during_scan", "code": 0])
                            break
                        }
                        // Mail not running or Automation not granted — skip this
                        // account rather than the whole sync.
                        let (text, code) = self.run(self.rawScript(account: target, start: start, count: count,
                                                                   cutoff: cutoff), tag: "raw")
                        guard let text else {
                            failures.append(["stage": "body_scan", "code": code])
                            if batches == 0 {
                                failed.append(target.id)
                                statuses.append(MailRawWindow.accountStatus(id: target.id, read: 0, skipped: [],
                                                                            failed: true, cutShort: false))
                                continue accounts
                            }
                            // A later batch failed: the earlier ones' records stand.
                            accountCutShort = true
                            break
                        }
                        batches += 1
                        let batch = MailRawWindow.parse(text)
                        skipped.formUnion(batch.skipped)
                        MailRawWindow.append(batch.records, to: &kept, seen: &seen)
                        window = MailRawWindow.next(after: batch, start: start)
                    }
                    if !skipped.isEmpty {
                        skippedMessages += skipped.count
                        failures.append(["stage": "body_record_skipped", "code": 0])
                    }
                    if accountCutShort { cutShort = true }
                    chunks.append(kept.isEmpty ? "" : kept.joined(separator: "\u{02}") + "\u{02}")
                    succeeded.append(target.id)
                    statuses.append(MailRawWindow.accountStatus(id: target.id, read: kept.count, skipped: skipped,
                                                                failed: false, cutShort: accountCutShort))
                }
                self.post(raw: self.mergeRawChunks(chunks), coverage: [
                    "version": 2,
                    "account_inventory": names.map { ["id": $0, "label": inventory[$0]!] },
                    "successful_account_ids": succeeded, "failed_account_ids": failed,
                    "accounts": succeeded.compactMap { inventory[$0] },
                    "failed_accounts": failed.compactMap { inventory[$0] },
                    "complete": !names.isEmpty && failed.isEmpty && skippedMessages == 0 && !cutShort,
                    // Rows from an account with a skipped message stay readable, but the
                    // scan is not decode-complete, so no reference is resolved from it.
                    "decode_complete": skippedMessages == 0,
                    "failure_diagnostics": failures,
                    // Added fields (an older service ignores them): each account's outcome, so
                    // the accounts that completed can be used when another did not, and the
                    // window every account was read to.
                    "account_status": statuses,
                    "body_window": ["since": cutoff, "min": MailRawWindow.floor, "max": MailRawWindow.cap] as [String: Any],
                ])
            }
        }
    }

    func syncHistory() {
        scanLock.lock()
        if historyInFlight {
            scanLock.unlock()
            return
        }
        // Let launch headers establish readiness before any history work.
        // A later history tick refreshes native account identity independently.
        let names = lastAccountNames
        if names == nil && !headersCompleted {
            scanLock.unlock()
            scheduleHistoryRetry()
            return
        }
        historyInFlight = true
        scanLock.unlock()
        beginIdentityCapture { [weak self] capture in
            guard let self else { return }
            guard let capture else {
                self.scanLock.lock(); self.historyInFlight = false; self.scanLock.unlock()
                return
            }
            DispatchQueue.global(qos: .utility).async { [weak self] in
                guard let self else { return }
                var deferredToHeaders = false
                defer {
                    self.scanLock.lock(); self.historyInFlight = false; self.scanLock.unlock()
                    let attempted = !deferredToHeaders
                    Task { @MainActor in
                        SyncProgress.shared.mailHistoryFraction = nil
                        if attempted { SyncProgress.shared.mailHistoryLastSynced = Date() }
                    }
                }
                var identityMayRead = false
                var identityKnownEmpty = false
                defer { self.syncIdentity(capture: capture, readAccounts: identityMayRead, knownEmpty: identityKnownEmpty) }
                // Mail closed: sync() already reads headers AND history from the
                // index on its own 5-minute cadence.
                guard self.isMailRunning() else { return }
                // Refresh ID/name pairs before trusting either source. A cached
                // display-name list cannot detect account replacement or renaming.
                let enumeration = self.accountNames()
                if case .accounts(let accounts) = enumeration {
                    identityKnownEmpty = accounts.isEmpty
                    identityMayRead = !accounts.isEmpty
                    AccountLabelCache.learn(accounts: accounts)
                    if self.syncHistoryFromIndex(accounts: accounts) { return }
                }
                // Fallback: the AppleScript walk. Headers first, always. This walk
                // reads up to two years of mail; the header read it would otherwise
                // queue ahead of is what the Daily Summary and every "check my
                // emails" wait on (see headersCompleted). Wait for the launch read
                // to reach a terminal state instead of racing it.
                guard self.headersDone else {
                    deferredToHeaders = true
                    self.scheduleHistoryRetry()
                    return
                }
                if !self.walkHistoryWithAppleScript(enumeration: enumeration) {
                    identityMayRead = false
                }
            }
        }
    }

    /// One retry chain at a time, so repeated calls can't stack.
    private func scheduleHistoryRetry() {
        scanLock.lock()
        let alreadyWaiting = historyWaitScheduled
        historyWaitScheduled = true
        scanLock.unlock()
        guard !alreadyWaiting else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in
            guard let self else { return }
            self.scanLock.lock(); self.historyWaitScheduled = false; self.scanLock.unlock()
            self.syncHistory()
        }
    }

    /// Read history from Mail's local index while Mail is running.
    /// Returns false (caller falls back to the AppleScript walk) when the
    /// index can't be read (no Full Disk Access, locked past the busy
    /// timeout) or its account labels can't be trusted.
    private func syncHistoryFromIndex(accounts: [String: String]) -> Bool {
        let captured = historyState.capture()
        guard captured.identities == accounts else { return true } // superseded enumeration
        if accounts.isEmpty {
            historyState.publishEmptyInventory { post(history: "") }
            return true
        }
        guard let history = dbReader.readTrustedHistory(forAccounts: accounts) else { return false }
        historyState.replace(generation: captured.generation) { post(history: history) }
        return true
    }

    /// The AppleScript history walk, incremental where it safely can be: a
    /// full walk on first use, after any failed or interrupted account, and at
    /// least every six hours; otherwise only back to just before the newest
    /// row already held (see HistoryMerge).
    // False means this walk actually observed Mail closing. Content failures,
    // caps and superseded cache commits do not themselves invalidate accounts.
    private func walkHistoryWithAppleScript(enumeration: AccountEnumeration) -> Bool {
        Task { @MainActor in SyncProgress.shared.mailHistoryFraction = 0 }
        let targets: [AccountTarget?]
        let accounts: [String: String]
        switch enumeration {
        case .accounts(let current):
            accounts = current
            targets = current.sorted { $0.key < $1.key }.map { AccountTarget(id: $0.key, label: $0.value) }
        case .unavailable:
            // Do not replace persisted history with an unauthenticated unified
            // read or a C3-only failure. Recent header fallback is independent.
            return true
        case .duplicateLabels:
            return true  // sync() has already posted the actionable diagnostic.
        }

        let captured = historyState.capture()
        guard captured.identities == accounts else { return true }
        let previousState = captured.accounts
        let now = Date().timeIntervalSince1970
        var nextState: [String: MailHistoryAccount] = [:]
        var merged: [MailHistoryAccount] = []
        var interrupted = false

        for (idx, target) in targets.enumerated() {
            let label = target?.label ?? "Mail"
            // Retained history is keyed by the captured native ID, never label.
            let currentID = target?.id ?? ""
            let previous = currentID.isEmpty ? nil : previousState[currentID]
            let cutoff = HistoryMerge.incrementalCutoff(previous: previous,
                                                       currentAccountID: currentID, now: now)
            var walk = MailHistoryWalk(label: label, accountID: target == nil ? "*" : currentID,
                                       rows: [], attempted: 0, skipped: 0,
                                       reachedCap: false, failure: nil, cutoff: cutoff)
            if interrupted {
                walk.failure = "interrupted"
            } else {
                var start = 1
                while start <= historyCap {
                    // Yield Mail's single Apple Event channel to any header or
                    // raw read a caller is waiting on, checked per batch — so an
                    // on-demand request waits out one in-flight batch instead of
                    // the whole walk.
                    while scanWaiting { Thread.sleep(forTimeInterval: 1.0) }
                    // Re-check per batch, not just at entry: a user closing Mail
                    // mid-walk would otherwise see it pop right back open on the
                    // next `tell application "Mail"`. Bail instead; this and
                    // every remaining account are marked interrupted, and keep
                    // their previous rows.
                    guard isMailRunning() else {
                        interrupted = true
                        walk.failure = "interrupted"
                        break
                    }
                    let (text, _) = run(historyBatchScript(
                        account: target, start: start, count: historyBatchSize,
                        cutoff: cutoff), tag: cutoff == nil ? "history" : "history-incremental")
                    guard let text else { walk.failure = "failed"; break }
                    let parts = text.split(separator: "\n", maxSplits: 1,
                                           omittingEmptySubsequences: false)
                    let state = parts.first?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                    guard state == "DONE" || state == "CONTINUE" else {
                        walk.failure = "failed"
                        break
                    }
                    // Rows held between walks are Unix time; the script printed wall-clock.
                    if parts.count > 1 { HistoryMerge.absorb(HistoryMerge.unixEpochLines(String(parts[1])), into: &walk) }
                    if walk.failure != nil { break }

                    // Progress spans all accounts, so a two-account sync doesn't
                    // run the bar to 100% and then start over.
                    let scanned = min(start + historyBatchSize - 1, historyCap)
                    let within = min(1.0, Double(scanned) / Double(historyCap))
                    let fraction = (Double(idx) + within) / Double(targets.count)
                    Task { @MainActor in SyncProgress.shared.mailHistoryFraction = fraction }

                    if state == "DONE" { break }
                    if start + historyBatchSize - 1 >= historyCap {
                        walk.reachedCap = true
                    }
                    start += historyBatchSize
                }
            }
            let account = HistoryMerge.merge(previous: previous, walk: walk,
                                             now: now, cap: historyCap)
            merged.append(account)
            if !currentID.isEmpty { nextState[currentID] = account }
        }

        historyState.commit(generation: captured.generation, accounts: nextState) {
            post(history: HistoryMerge.render(merged))
        }
        return !interrupted
    }

    // MARK: - Posting

    private func postEmptyAccounts(readSource: String) {
        markHeadersCompleted()
        laneAcks.clear("email_headers")
        let endpoint = HarborClient.baseURL.appendingPathComponent("assistant/sync/emails")
        historyState.publishEmptyInventory {
            // Zero accounts is a complete, empty read, not a failure. It is
            // still something the person can act on, so the same update says so.
            MailHistoryTransport.postEmptyAccounts(to: endpoint, readSource: readSource,
                                                   reason: Self.notConfiguredReason,
                                                   reasonKind: "mail_not_configured")
        }
    }

    private func post(headers: String, available: Bool, reason: String,
                      readSource: String, history: String? = nil,
                      historyGeneration: UInt64? = nil, folders: String? = nil,
                      junk: String? = nil) {
        // The launch header read has reached a terminal state, so the history
        // walk may start (see syncHistory).
        markHeadersCompleted()
        if available { noteMailRead(live: readSource == "mail_app" || readSource == "mail_fetch") }
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/emails")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var payload: [String: Any] = [
            "headers": headers,
            "diagnostics": ["available": available, "reason": reason,
                            "syncing": false, "read_source": readSource]
        ]
        // Which address each Mail account signed in with (Mail names a Google
        // account "Google"), so the service can match it to a connected Gmail.
        if available {
            let addresses = MailAccountAddresses.read()
            // A successful read that finds none sends {} so the service forgets an old map.
            // (An unreadable store also returns [:], so only a readable file counts as a read.)
            if !addresses.isEmpty || FileManager.default.isReadableFile(atPath: MailAccountAddresses.defaultPath) {
                payload["account_addresses"] = addresses
            }
        }
        // An empty successful scan must clear older history, too. Bundle it
        // with the headers so a date lookup cannot see mismatched snapshots.
        if let history { payload["history"] = history }
        // Unread mail outside the Inbox, kept apart from it by the service (an older one ignores it).
        if let folders { payload["folder_headers"] = folders }
        // Unread Junk, apart from everything else: the service keeps only known senders.
        if let junk { payload["junk_headers"] = junk }
        req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
        if history != nil {
            // The history path keeps its own generation logic, untouched; it is
            // never skipped and never acknowledged, so the next post is a full one.
            laneAcks.clear("email_headers")
            if !historyState.replace(generation: historyGeneration, enqueue: {
                URLSession.shared.dataTask(with: req).resume()
            }) {
                // Preserve successful header readiness independently when an
                // identity/source observation superseded the history read.
                payload.removeValue(forKey: "history")
                req.httpBody = try? JSONSerialization.data(withJSONObject: payload)
                URLSession.shared.dataTask(with: req).resume()
            }
        } else if available {
            // The same headers, folders and Junk as the last acknowledged full post,
            // read the same way: send their hash with this read's diagnostics and
            // addresses, and the full post only if the service doesn't apply it.
            let hash = LaneAcks.hash([("headers", headers), ("folder_headers", folders), ("junk_headers", junk)])
            let kind = "read_source:" + readSource
            if laneAcks.fresh("email_headers", hash: hash, kind: kind, now: Date()) {
                var unchanged: [String: Any] = ["lane": "email_headers", "hash": hash,
                                                "diagnostics": payload["diagnostics"] ?? [String: Any]()]
                if let addresses = payload["account_addresses"] { unchanged["account_addresses"] = addresses }
                if postUnchanged(unchanged, lane: "email_headers") { return }
            }
            postAcked(req, lane: "email_headers", hash: hash, kind: kind)
        } else {
            laneAcks.clear("email_headers")
            URLSession.shared.dataTask(with: req).resume()
        }
    }

    private func post(raw: String, coverage: [String: Any] = [:]) {
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/emails")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["raw": raw, "raw_coverage": coverage])
        // An empty body (no accounts, a failed scan) is small: always sent in full.
        guard !raw.isEmpty else {
            laneAcks.clear("email_raw")
            URLSession.shared.dataTask(with: req).resume()
            return
        }
        // Same bodies as the last acknowledged full post: send their hash and this
        // scan's coverage (the service applies the coverage as sent).
        let hash = LaneAcks.hash([("raw", raw)])
        if laneAcks.fresh("email_raw", hash: hash, kind: "raw", now: Date()),
           postUnchanged(["lane": "email_raw", "hash": hash, "raw_coverage": coverage], lane: "email_raw") {
            return
        }
        postAcked(req, lane: "email_raw", hash: hash, kind: "raw")
    }

    // MARK: - Unchanged-content skip (POST /assistant/sync/unchanged)

    private let laneAcks = LaneAcks()

    /// A full post whose HTTP 200 makes `hash` the lane's acknowledged content;
    /// any other outcome clears it. The request itself is sent exactly as before.
    private func postAcked(_ req: URLRequest, lane: String, hash: String, kind: String) {
        let posted = Date()
        URLSession.shared.dataTask(with: req) { [weak self] _, response, error in
            if error == nil, (response as? HTTPURLResponse)?.statusCode == 200 {
                self?.laneAcks.record(lane, hash: hash, kind: kind, at: posted)
            } else {
                self?.laneAcks.clear(lane)
            }
        }.resume()
    }

    /// POST /assistant/sync/unchanged and wait for the answer (the scans post from
    /// a utility queue inside their claimScan window, so a fallback full post is
    /// still sent before the next scan can post). True only for HTTP 200 with
    /// "applied": true; an older service (404), another hash, an error or a
    /// timeout is false, and the caller sends the full post. Never waits on main.
    private func postUnchanged(_ body: [String: Any], lane: String) -> Bool {
        guard !Thread.isMainThread else { return false }
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/unchanged")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        // The service is local: a slow answer is treated as no answer, and the full post follows.
        req.timeoutInterval = 10
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        let done = DispatchSemaphore(value: 0)
        let answer = LaneAcks.Answer()
        URLSession.shared.dataTask(with: req) { data, response, error in
            if error == nil, (response as? HTTPURLResponse)?.statusCode == 200, let data,
               let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               reply["applied"] as? Bool == true {
                answer.set(true)
            }
            done.signal()
        }.resume()
        _ = done.wait(timeout: .now() + 12)
        let applied = answer.value
        if !applied { laneAcks.clear(lane) }
        return applied
    }

    /// Per lane ("email_headers", "email_raw"): the hash of the last full post the
    /// service answered with HTTP 200, the kind of read it came from, and when.
    /// A skip is offered only for the same hash and kind within `fullPostInterval`
    /// of that post, so a full post still goes out at least hourly. Kept inside
    /// this file (not shared with MessagesReader's SyncLaneHash) so the spliced
    /// native Mail flow checks compile on their own.
    final class LaneAcks {
        static let fullPostInterval: TimeInterval = 3600

        private struct Ack { let hash: String; let kind: String; let at: Date }
        private let lock = NSLock()
        private var acks: [String: Ack] = [:]

        final class Answer {
            private let lock = NSLock()
            private var applied = false
            func set(_ value: Bool) { lock.lock(); applied = value; lock.unlock() }
            var value: Bool { lock.lock(); defer { lock.unlock() }; return applied }
        }

        func fresh(_ lane: String, hash: String, kind: String, now: Date) -> Bool {
            lock.lock(); defer { lock.unlock() }
            guard let ack = acks[lane], ack.hash == hash, ack.kind == kind else { return false }
            let age = now.timeIntervalSince(ack.at)
            return age >= 0 && age < Self.fullPostInterval
        }

        func record(_ lane: String, hash: String, kind: String, at: Date) {
            lock.lock(); acks[lane] = Ack(hash: hash, kind: kind, at: at); lock.unlock()
        }

        func clear(_ lane: String) {
            lock.lock(); acks[lane] = nil; lock.unlock()
        }

        /// Same definition as service/tools/sync_lanes.py and SyncLaneHash
        /// (MessagesReader.swift): sha256 over the UTF-8 bytes of, for each field
        /// sent (nil = not sent), name + U+001F + value + U+001E; lowercase hex.
        /// [("lines", "V2 | 1 | U | chat:1 | Ann | Ann: hi \u{2615}")]
        /// -> d18070c797ed18b736d07292e417bf0eadfaa06e0b2e0c97dbabfdba51b35cf5
        static func hash(_ fields: [(String, String?)]) -> String {
            var hasher = SHA256()
            for (name, value) in fields {
                guard var text = value else { continue }
                hasher.update(data: Data(name.utf8))
                hasher.update(data: Data([0x1F]))
                text.withUTF8 { hasher.update(bufferPointer: UnsafeRawBufferPointer($0)) }
                hasher.update(data: Data([0x1E]))
            }
            return hasher.finalize().map { String(format: "%02x", $0) }.joined()
        }
    }

    private func post(history: String) {
        MailHistoryTransport.post(history, to: HarborClient.baseURL.appendingPathComponent("assistant/sync/emails"))
    }

    // Report whether the last inbox read actually succeeded (permission), sent
    // on EVERY sync — including empty or failed ones that carry no headers — so
    // the backend's "no data" message reflects real state instead of always
    // implying permission is missing.
    //
    // `kind` is the reason_kind the Brief keys its button on: "full_disk_access",
    // "mail_automation" or "mail_not_configured", or "" when no setting helps.
    private func postDiagnostic(available: Bool, reason: String, kind: String = "") {
        // Unavailable is terminal too — the history walk must not wait on a read
        // that already reported it can't happen.
        markHeadersCompleted()
        laneAcks.clear("email_headers")
        let url = HarborClient.baseURL.appendingPathComponent("assistant/sync/emails")
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        var diagnostics: [String: Any] = ["available": available, "reason": reason]
        if !kind.isEmpty { diagnostics["reason_kind"] = kind }
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["diagnostics": diagnostics])
        URLSession.shared.dataTask(with: req).resume()
    }

    private static let notConfiguredReason =
        "Mail has no accounts set up yet. Add one in Mail, and Harbor will read it from there."

    /// Why every account's AppleScript read failed, from its error number.
    /// -1743 is macOS refusing Automation; -1712 is Mail not answering in time.
    private static func scriptFailure(code: Int) -> (kind: String, reason: String) {
        switch code {
        case -1743:
            return ("mail_automation",
                    "Harbor isn't allowed to read Mail yet. Turn on Mail for Harbor in System Settings > "
                        + "Privacy & Security > Automation.")
        case -1712:
            return ("", "Mail was too slow to answer. Harbor will try again in a few minutes.")
        default:
            return ("", "Mail didn't answer. Harbor will try again in a few minutes.")
        }
    }

    // MARK: - Backend start-up retry

    // When the backend isn't listening yet, a scan's first request fails and the
    // scan is dropped. These re-run it on a short schedule, about five minutes
    // in all, one pending retry per lane; the regular timers take over after.
    // Same schedule and rules as NativeBackendRetry (MessagesReader.swift),
    // kept here so the spliced native Mail flow checks compile on their own.
    private static let backendRetryDelays: [TimeInterval] = [3, 8, 20, 60, 60, 60, 60]
    private let backendRetryLock = NSLock()
    private var backendRetryAttempts: [String: Int] = [:]
    private var backendRetryPending: Set<String> = []

    /// Only "nothing is listening" failures are retried. An HTTP error, a
    /// cancelled request or a timeout is an answer, not the backend's absence.
    /// The next completed begin resets the lane (backendReached), so a later
    /// backend restart gets the full schedule again.
    private static func backendUnreachable(_ error: Error?) -> Bool {
        guard let error = error as? URLError else { return false }
        // A timeout is not on the list: something accepted the connection
        // and was slow, which a re-read can't help and could pile onto.
        return [.cannotConnectToHost, .networkConnectionLost,
                .cannotFindHost, .notConnectedToInternet, .dnsLookupFailed].contains(error.code)
    }

    private func scheduleBackendRetry(_ lane: String, _ action: @escaping () -> Void) {
        backendRetryLock.lock()
        let attempt = backendRetryAttempts[lane] ?? 0
        guard !backendRetryPending.contains(lane), attempt < Self.backendRetryDelays.count else {
            backendRetryLock.unlock()
            return
        }
        backendRetryPending.insert(lane)
        backendRetryAttempts[lane] = attempt + 1
        backendRetryLock.unlock()
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.backendRetryDelays[attempt]) { [weak self] in
            guard let self else { return }
            self.backendRetryLock.lock()
            self.backendRetryPending.remove(lane)
            self.backendRetryLock.unlock()
            action()
        }
    }

    private func backendReached(_ lane: String) {
        backendRetryLock.lock()
        backendRetryAttempts[lane] = 0
        backendRetryLock.unlock()
    }
}

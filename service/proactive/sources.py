"""What the proactive engine reads: items from every source, already cached.

Mail threads (the native Mail snapshot plus Gmail-linked accounts through the
shared mail caches), text conversation slices, Notes TODO lines, and the
calendar and reminders from the assistant store. Reads caches only: never a
native request, never a model call.

An item is one thread or conversation slice:
``{id, source, account, who, title, text, lines, received_ts, hash, replied,
ref}``. ``text`` is the bounded material the triage call reads; ``lines`` are
the verbatim incoming lines a quote may be copied from, by code.
"""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from service import hostplatform
from service.proactive import planted
from service.proactive.guard import clean
from service.school_hosts import is_school_domain

MAIL_WINDOW_S = 7 * 86400
TEXT_WINDOW_S = 4 * 86400
# After a gap (the Mac closed for days), the look-back reaches back to the last
# completed cycle, a little before it, up to this far.
MAX_LOOKBACK_S = 14 * 86400
LOOKBACK_MARGIN_S = 3600
PAST_CALENDAR_DAYS = 7
MAX_MAIL_THREADS = 40
MAX_CONVERSATIONS = 20
MAX_TEXT_LINES = 8
MAX_EXCERPT = 500
MAX_ITEM_CHARS = 1600
OWN = "me"
NO_SUBJECT = "(no subject)"


def _digest(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:20]


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


# --- accounts -------------------------------------------------------------------


def mailboxes() -> dict[str, dict]:
    """Every mailbox Harbor reads itself, as gmail_source.connected_accounts gives them:
    Google's, and on Linux the others too, each of those with its `provider`."""
    from service import gmail_source
    if hostplatform.IS_LINUX and hasattr(gmail_source, "mail_accounts"):
        return gmail_source.mail_accounts() or {}
    return gmail_source.connected_accounts() or {}


def mailboxes_last() -> dict[str, dict]:
    """{address: {part: when it was last read}} for mailboxes()."""
    from service import gmail_source
    if hostplatform.IS_LINUX and hasattr(gmail_source, "mail_last"):
        return gmail_source.mail_last() or {}
    return getattr(gmail_source, "_last", {}) or {}


def gmail_accounts() -> set[str]:
    """Accounts linked through Harbor itself: its Google sign-in, and on Linux every mailbox."""
    try:
        return {a.casefold() for a in mailboxes()}
    except Exception:  # noqa: BLE001 — no Google config: no linked accounts
        return set()


def own_account() -> str:
    """The owner's bucket: always "me", never an address. Texts, Notes,
    Reminders, EventKit calendars, Harbor-local items and Mail.app mail all
    belong here. An address would collide with a Google account linked under
    the same address (a NSU Workspace login) and leak the owner's texts
    into that account's view."""
    return OWN


def owner_label() -> str:
    """How the owner's bucket is shown: their name, else their first address."""
    try:
        from service.memory.identity import user_emails, user_name
        name = (user_name() or "").strip()
        if name:
            return name
        emails = list(user_emails())
        if emails:
            return emails[0]
    except Exception:  # noqa: BLE001
        pass
    return "Me"


def fetched_by_gmail(row: dict, linked: set[str]) -> bool:
    """A mail row Harbor's Google sign-in fetched for a linked account: its
    account is that address and so is its account id. A Mail.app copy under
    the same address has Mail's own account UUID and a "mail:" native id."""
    account = str(row.get("account") or "").strip().casefold()
    if not account or account not in linked:
        return False
    if str(row.get("native_id") or "").startswith("mail:"):
        return False
    return str(row.get("account_id") or "").strip().casefold() == account


def mail_account(row: dict, *, linked: set[str], own: str) -> str:
    return str(row.get("account")).strip().casefold() if fetched_by_gmail(row, linked) else own


def calendar_account(row: dict, *, linked: set[str], own: str) -> str:
    """A Google Calendar row (source_id "gcal:<email>:<event>") belongs to that
    linked account; every other calendar, reminder or local row is the owner's."""
    source_id = str(row.get("source_id") or "")
    if source_id.startswith("gcal:"):
        email = source_id[len("gcal:"):].split(":", 1)[0].strip().casefold()
        if email in linked:
            return email
    return own


# --- mail -----------------------------------------------------------------------

_PREFIX = re.compile(r"^\s*(?:re|fwd?|aw|sv)\s*:\s*", re.I)
# Any reply or forward marker, in the forms mail clients write ("Re[2]:", "WG:", "TR:", "RES:",
# "Antw:", "VS:", "RV:", "回复：", a full-width colon), read after Unicode folding. Wider than
# _PREFIX on purpose and used only to decide that a subject is NOT a thread's first message
# (_subject_ts, _is_reply): a wrong yes here only means a tap card, while widening
# bare_subject would change which threads are grouped together.
_REPLY_PREFIX = re.compile(r"^\s*(?:(?:re|fwd?|fw|aw|sv|wg|tr|res|antw|vs|r|rv|回复|转发|答复)(?:\[\d+\])?\s*[:：]\s*)+", re.I)


def is_reply_subject(subject) -> bool:
    import unicodedata
    return bool(_REPLY_PREFIX.match(unicodedata.normalize("NFKC", str(subject or ""))))


def sent_rows() -> list[dict]:
    """The user's own recent sent mail from the Google-linked accounts (headers
    only: gmail_source._sync_sent). Empty when nothing is linked."""
    try:
        from service import gmail_source
        return gmail_source.sent_rows()
    except Exception:  # noqa: BLE001
        return []


# How often Apple Mail's Sent list is read, for "already contacted" (sent_check) and
# for "already answered" in accounts that aren't Google-linked (answered_by_sent): a
# request to the app, which reads Mail's own index on disk. Never a network call.
NATIVE_SENT_EVERY_S = 300.0
NATIVE_SENT_DAYS = 8                     # Gmail's window (gmail_source.SENT_DAYS); outlasts MAIL_WINDOW_S
# One read of Apple Mail's Sent list serves every caller: followups needs the app's
# limit (its 30-day "writes to often" window), all_sent_rows keeps NATIVE_SENT_DAYS.
NATIVE_SENT_READ_DAYS = 31
NATIVE_SENT_TIMEOUT_S = 10.0
NATIVE_SENT_RETRY_S = 30.0               # after a failed read, before the next try
_native_sent: list[dict] = []            # the last good read, NATIVE_SENT_DAYS of it
_native_sent_all: list[dict] = []        # the last good read, all of it
_native_sent_at: float | None = None     # when the last good read began
_native_sent_failed_at: float | None = None
_native_sent_task: asyncio.Task | None = None


def forget_native_sent() -> None:
    """Drop the shared Sent read (tests start each case cold)."""
    global _native_sent, _native_sent_all, _native_sent_at, _native_sent_failed_at, _native_sent_task
    _native_sent, _native_sent_all, _native_sent_at, _native_sent_failed_at, _native_sent_task = [], [], None, None, None


async def _read_native_sent(began: float, timeout: float) -> tuple[list[dict], float] | None:
    global _native_sent, _native_sent_all, _native_sent_at, _native_sent_failed_at
    try:
        from service.mail_memory import bridge
        rows, _capped = await asyncio.wait_for(
            bridge.read_sent(NATIVE_SENT_READ_DAYS, timeout=max(timeout - 1, timeout / 2)), timeout)
        rows = list(rows)
    except Exception:  # noqa: BLE001 — the app is away, Mail can't be read, or it took too long
        _native_sent_failed_at = began
        return None
    cutoff = began - NATIVE_SENT_DAYS * 86400
    _native_sent_all = rows
    _native_sent = [r for r in rows if not _finite(r.get("ts")) or float(r["ts"]) >= cutoff]
    _native_sent_at, _native_sent_failed_at = began, None
    return list(rows), began


async def read_native_sent(now: float | None = None, *,
                           timeout: float = NATIVE_SENT_TIMEOUT_S) -> tuple[list[dict], float] | None:
    """(Apple Mail's Sent rows for NATIVE_SENT_READ_DAYS, when that read began), or None
    when the latest read failed. Headers only, from Mail's own index on disk through the
    app; never a network call.

    Read at most every NATIVE_SENT_EVERY_S after a good read and NATIVE_SENT_RETRY_S
    after a failed one. A caller that comes while a read is in flight waits for that
    read instead of starting another or getting nothing; one that gives up (`timeout`)
    leaves it running for the next."""
    global _native_sent_task
    now = time.time() if now is None else now
    if _native_sent_at is not None and 0 <= now - _native_sent_at < NATIVE_SENT_EVERY_S:
        return list(_native_sent_all), _native_sent_at
    if _native_sent_failed_at is not None and 0 <= now - _native_sent_failed_at < NATIVE_SENT_RETRY_S:
        return None
    loop = asyncio.get_running_loop()
    task = _native_sent_task
    if task is None or task.done() or task.get_loop() is not loop:
        task = _native_sent_task = loop.create_task(_read_native_sent(now, timeout))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout)
    except Exception:  # noqa: BLE001 — too slow for this caller: not read
        return None


async def all_sent_rows(now: float | None = None) -> list[dict]:
    """sent_rows() plus Apple Mail's Sent mailboxes (NATIVE_SENT_DAYS), headers only,
    for sent_check and for answered_by_sent.

    sent_rows alone misses every account that isn't Google-linked. Read through
    read_native_sent: before each Brief build that reads mail, when a suggestion
    to contact someone is checked, and in the handled sweep while a mail item or such
    a suggestion stands. A read that fails keeps the last list: what's in it was sent
    either way, and no list means no match."""
    await read_native_sent(now)
    return sent_rows() + list(_native_sent)


def cached_native_sent() -> list[dict]:
    """Apple Mail's Sent rows as last read by all_sent_rows. No I/O, for the
    synchronous callers that check replies."""
    return list(_native_sent)


def answered_by_sent(sent: list[dict], *, account: str, subject: str, message_id: str, after: float,
                     sender: str = "") -> bool:
    """The user sent mail in this thread after its last incoming message: a
    reply to that exact message, one in the same account under the same
    subject ("Re: …" included) that went to the person who wrote, or, for a row
    with no reply header (Apple Mail's Sent list, whose account is Mail's own
    id), one under the same subject to the person who wrote the message."""
    want = bare_subject(subject).casefold()
    account = str(account or "").casefold()
    sender = str(sender or "").strip().casefold()
    for row in sent:
        if float(row.get("ts") or 0) <= after:
            continue
        # Ids as _message_key reads them: Mail.app copies a Message-ID without its
        # angle brackets, Gmail keeps them, and case is not meaningful.
        in_reply_to = str(row.get("in_reply_to") or "").strip().strip("<>").casefold()
        if message_id and in_reply_to == str(message_id).strip().strip("<>").casefold():
            return True
        if want and str(row.get("account") or "").casefold() == account \
                and bare_subject(row.get("subject") or "").casefold() == want:
            # The subject alone is no proof: it must have gone to the person who wrote.
            from service.proactive import sent_check
            if sender and any(address == sender for _name, address in sent_check.recipients(row.get("to"))):
                return True
        # Any account (a Gmail web or phone reply to a thread Mail.app copied, whose
        # account is Mail's own name), with or without a reply header of its own.
        if want and sender and row.get("to") \
                and bare_subject(row.get("subject") or "").casefold() == want:
            from service.proactive import sent_check
            if any(address == sender for _name, address in sent_check.recipients(row.get("to"))):
                return True
    return False


def bare_subject(subject: str) -> str:
    subject = str(subject or "")
    while (match := _PREFIX.match(subject)):
        subject = subject[match.end():]
    return subject.strip()


def _address(row: dict) -> str:
    """The address a mail row was really sent from, "" when there is none to
    trust (service/mail_sender.py: the one strict reading every caller shares)."""
    from service import mail_sender
    return mail_sender.real_address(row.get("sender"), row.get("sender_address"))


def odd_sender(row: dict) -> bool:
    """The display name is dressed up as an address, or the From value can't be
    read cleanly (mail_sender.is_odd). Such mail is shown by its real address and
    nothing is done on its strength without a tap (autoadd.plan_for)."""
    from service import mail_sender
    return mail_sender.is_odd(row.get("sender"), row.get("sender_address"))


def shown_sender(row: dict) -> str:
    """Who a mail row is from, as shown: the name, or for an odd sender the real address alone."""
    from service import mail_sender
    shown = mail_sender.shown(row.get("sender"), row.get("sender_address"))
    return clean(planted.name(shown, mail_sender.real_address(row.get("sender"), row.get("sender_address"))), 80) or "Unknown sender"


def _is_mine(row: dict, mine) -> bool:
    """The row is the user's own: its real address is theirs AND it is not odd
    (mail_sender.is_own). A row with no real address is never the user's."""
    from service import mail_sender
    return mail_sender.is_own(row.get("sender"), row.get("sender_address"), mine)


def reply_ref_for_row(row: dict) -> dict | None:
    """W3's reply_ref for a raw mail-cache row ({message_id, account,
    account_id}); None when the row can't be replied to (no Message-ID)."""
    try:
        from service.assistant.email_reply_api import reply_ref_for_row as build
        return build(row)
    except ImportError:
        message_id, account = str(row.get("message_id") or "").strip(), str(row.get("account") or "").strip()
        if not message_id or not account:
            return None
        return {"message_id": message_id, "account": account, "account_id": str(row.get("account_id") or "").strip()}


def _message_key(row: dict) -> str:
    return str(row.get("message_id") or "").strip().strip("<>").casefold()


def _participants(row: dict, mine) -> set[str]:
    """The people on a message other than the user: its sender, and everyone it
    went to or copied. Addresses, casefolded."""
    from service.proactive import sent_check
    mine = {str(m).casefold() for m in (mine or ())}
    people = set()
    if odd_sender(row):
        return people                     # a dressed-up sender can't say whose conversation it is
    if not _is_mine(row, mine):
        address = _address(row)
        if address:
            people.add(address.casefold())
    for field in ("to", "cc"):
        people.update(a for _n, a in sent_check.recipients(row.get(field)) if a not in mine)
    return people


def split_threads(messages: list[dict], mine) -> list[list[dict]]:
    """One subject's messages as separate conversations: two messages belong
    together when one replies to the other (In-Reply-To or References name its
    Message-ID) or they share a person besides the user. A message with no one
    to go by (the user's own row with no recipients, a dressed-up sender) joins
    the conversation next to it: the one before, or for the first, the one after.
    Order is kept within each."""
    parent = list(range(len(messages)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    by_person: dict[str, int] = {}
    by_id: dict[str, int] = {}
    for i, row in enumerate(messages):
        key = _message_key(row)
        if key:
            by_id.setdefault(key, i)
    for i, row in enumerate(messages):
        links = [str(row.get("in_reply_to") or "")] + str(row.get("references") or "").split()
        for link in links:
            j = by_id.get(link.strip().strip("<>").casefold())
            if j is not None:
                join(i, j)
        people = _participants(row, mine)
        if not people and not any(by_id.get(l.strip().strip("<>").casefold()) is not None for l in links) \
                and len(messages) > 1:
            join(i, i - 1 if i else 1)
        for person in people:
            if person in by_person:
                join(i, by_person[person])
            else:
                by_person[person] = i
    groups: dict[int, list[dict]] = {}
    for i, row in enumerate(messages):
        groups.setdefault(find(i), []).append(row)
    return [groups[k] for k in sorted(groups)]


def dedupe_copies(rows: list[dict], linked: set[str]) -> list[dict]:
    """One row per message. The same email often arrives twice — through a
    Google-linked account (read-only) and through Mail.app. A copy with a body
    wins, so a header-only Mail.app row never replaces the text the Google copy
    carries; between copies alike in that, the Mail.app copy (the one Harbor can
    reply from) wins."""
    def rank(row):
        native = not fetched_by_gmail(row, linked)
        return (bool(row.get("body")), native, bool(row.get("account_id")))
    best: dict[str, dict] = {}
    loose: dict[tuple, dict] = {}
    for row in rows:
        key = _message_key(row)
        if key:
            if key not in best or rank(row) > rank(best[key]):
                best[key] = row
            continue
        ident = (_address(row), bare_subject(clean(row.get("subject"), 200)).casefold(), round(float(row["ts"]) / 300))
        if ident not in loose or rank(row) > rank(loose[ident]):
            loose[ident] = row
    kept = list(best.values())
    seen = {(_address(r), bare_subject(clean(r.get("subject"), 200)).casefold(), round(float(r["ts"]) / 300))
            for r in kept}
    kept += [r for k, r in loose.items() if k not in seen]
    return kept


def lookback(base: float, now: float, last_cycle_ts: float | None) -> float:
    """How far back a source reads: its fixed window, or, when the last completed
    cycle is further back than that, back to it (with a margin), at most MAX_LOOKBACK_S.
    Nothing that arrived while no cycle ran falls out of view."""
    if not _finite(last_cycle_ts) or float(last_cycle_ts) > now:
        return base
    return max(base, min(now - float(last_cycle_ts) + LOOKBACK_MARGIN_S, MAX_LOOKBACK_S))


def last_cycle_ts() -> float | None:
    """When the last completed cycle read the sources (the Brief state's as_of), or None."""
    try:
        from service.proactive.store import store
        stamp = (store().state() or {}).get("as_of")
    except Exception:  # noqa: BLE001 — no state: the fixed windows
        return None
    return float(stamp) if _finite(stamp) else None


def known_item_ids() -> dict[str, str]:
    """The mail and text item ids the last saved cycle had (its `seen` and its
    threads), each with the address its newest incoming mail came from ("" when
    none is on record), or none."""
    try:
        from service.proactive.store import store
        state = store().state() or {}
        ids: dict[str, str] = {}
        for key, entry in (state.get("seen") or {}).items():
            sender = entry.get("sender") if isinstance(entry, dict) else None
            ids[str(key)] = sender.strip().casefold() if isinstance(sender, str) else ""
        for thread in state.get("threads") or []:
            tid = thread.get("id") if isinstance(thread, dict) else None
            if isinstance(tid, str) and tid.startswith("thread:"):
                ids.setdefault(tid[len("thread:"):], "")
        return ids
    except Exception:  # noqa: BLE001 — no state: every subject's first conversation keeps the subject's id
        return {}


def mail_rows(now: float, linked: set[str] | None = None, window: float = MAIL_WINDOW_S,
              counts: dict | None = None, sent: list[dict] | None = None,
              mine: set[str] | None = None) -> list[dict]:
    """The last week's mail rows (`window`, wider after a gap: lookback), one per
    message: the body snapshot, the raw body cache (Mail.app and Google-linked
    accounts, the rows W3's reply path reads), cached headers for anything
    without a body, and unread mail a rule or filter moved out of the Inbox
    (email_tools.folder_rows, each with its `folder`). What the folder reads' cap
    left out is counted under `counts`' "cut". Unread Junk/Spam (email_tools.junk_rows,
    marked `junk`) only from a sender the person knows (known_junk_sender); the rest
    of Junk is left out uncounted. `sent` and `mine` as in collect (read when None)."""
    from service.tools import email_tools as mail
    linked = gmail_accounts() if linked is None else linked
    rows: list[dict] = []
    try:
        snapshot = mail.raw_email_snapshot()
    except Exception:  # noqa: BLE001
        snapshot = None
    if snapshot is not None:
        rows += [dict(r) for r in snapshot.rows]
    try:
        rows += [dict(r) for r in mail._parse_raw()]
    except Exception:  # noqa: BLE001
        pass
    try:
        rows += [dict(r) for r in mail.header_rows(since_ts=now - window)]
    except Exception:  # noqa: BLE001
        pass
    try:
        rows += [dict(r) for r in mail.folder_rows(since_ts=now - window)]
        if counts is not None:
            own = own_account()
            for label, account_id, n in mail.folder_cuts():
                note_cut(counts, mail_account({"account": label, "account_id": account_id}, linked=linked, own=own),
                         "mail", n)
    except Exception:  # noqa: BLE001 — the Inbox rows still stand
        pass
    try:
        junk = mail.junk_rows(since_ts=now - window)
        if junk:
            if sent is None:
                sent = sent_rows() + cached_native_sent()
            if mine is None:
                from service.memory.identity import user_emails
                mine = {e.casefold() for e in user_emails()}
            from service.proactive import mail_known
            contacts = mail_known.read_contact_addresses()
            rows += [dict(r) for r in junk if known_junk_sender(r, sent=sent, contacts=contacts, mine=mine)]
    except Exception:  # noqa: BLE001 — Junk is an addition: everything else stands
        pass
    rows = [r for r in rows if _finite(r.get("ts")) and now - window <= r["ts"] <= now + 300]
    return dedupe_copies(mail.mark_unsubscribe(rows), linked)


def known_junk_sender(row: dict, *, sent, contacts, mine) -> bool:
    """A Junk row's exact sender address is a saved contact or one the person wrote to
    before it arrived (mail_known.known). Never a display-name match (a spoofed name is
    the whole risk in Junk), never a sender whose name poses as an address."""
    from service.proactive import mail_known
    if odd_sender(row):
        return False
    return mail_known.known(_address(row), before_ts=row.get("ts"), sent_rows=list(sent or []), sent_fresh=True,
                            contact_addresses=contacts, mine=mine or set())[0]


def user_addresses() -> set[str]:
    """Every address the user receives at: Mail's account addresses (which carry
    each account's aliases), the Google-linked accounts, and the accounts their
    sent mail went out from (send-as addresses)."""
    mine: set[str] = set()
    try:
        from service.memory.identity import user_emails
        mine |= {e.casefold() for e in user_emails()}
    except Exception:  # noqa: BLE001
        pass
    mine |= gmail_accounts()
    try:
        for row in sent_rows() + cached_native_sent():
            for field in ("account", "from", "sender_address"):
                value = str(row.get(field) or "").strip().casefold()
                if "@" in value and " " not in value:
                    mine.add(value.strip("<>"))
    except Exception:  # noqa: BLE001
        pass
    return {m for m in mine if m}


def _sent_to_list(row: dict) -> bool:
    """None of the user's known addresses is in To or Cc. Only when Cc is known
    (a row from a reader that doesn't carry it can't tell a copied person from a
    list). A weak sign: a blind copy, a group alias (team@, a family list) and a
    forwarding address the user never sends from all look the same."""
    to = str(row.get("to") or "").casefold()
    if not to or "cc" not in row:
        return False
    mine = user_addresses()
    addressed = to + " " + str(row.get("cc") or "").casefold()
    return bool(mine) and not any(m in addressed for m in mine)


# Signs that settle it alone: a mailing list's own header, when the reader carries
# one, a no-reply mailbox (no person writes from one), and mail that is only about
# a subscription or a withheld sign-in code. What still needs the user from such
# mail is read anyway (recall_reason, critical_account_mail).
DECISIVE_BULK = frozenset({"list_header", "list_platform", "no_reply", "list_mailbox", "notice"})
# The independent kinds of evidence the two-sign rule counts. Every sign about who
# sent it (mailbox, domain, display name) is one fact: "Jane (Apple) <jane@apple.com>"
# is an Apple employee, not two signs. Footer, sales words and a list's tag are the
# content's one fact. The recipients' shape and a marketing service's Message-ID
# are each their own.
_SIGN_FAMILY = {"sender_local": "sender", "sender_domain": "sender", "sender_name": "sender", "sender_brand": "sender",
                "footer": "content", "promo": "content", "list_tag": "content"}
# Sales wording in the message's own opening (narrow: a friend's "garage sale?"
# alone is one sign of content and nothing else).
_BODY_PROMO = re.compile(r"\b(?:\d+% off|save \d+%?|shop now|new arrivals|limited time|coupon|promo code|"
                         r"job alerts?|jobs? (?:for you|near you|matching)|new jobs?)\b", re.I)
# The mail app's marks are about one message, never shared with a copy or a later one of the
# same subject: each copy is marked on its own (email_tools.mark_unsubscribe).
_OWN_SIGNS = frozenset({"unsubscribe", "promotions"})
# What never counts against someone the user knows.
_KNOWN_IGNORES = _OWN_SIGNS | {"sender_brand"}
# Words in a subject that can mean something the user owes, waits for or could lose. Mail
# carrying one is never hidden for being filed under Promotions.
_MATTERS = re.compile(
    r"\b(?:bills?|billing|invoices?|statements?|payments?|paid|deposits?|due|overdue|balances?|refunds?|fees?|fines?|"
    r"renew\w*|expir\w*|cancel\w*|reschedul\w*|postpone\w*|leases?|rent|housing|contracts?|trials?|"
    r"appointments?|reservations?|bookings?|itinerar\w*|flights?|tickets?|check[- ]?in|"
    r"tax(?:es)?|tuition|financial aid|fafsa|scholarships?|grants?|"
    r"enrol\w*|regist\w*|deadlines?|appl(?:y|ied|ications?)|admissions?|admitted|accepted|interviews?|offer letter|"
    r"hired|hiring|assessments?|orders?|ordered|receipts?|shipped|shipments?|shipping update|deliver(?:y|ies|ed)|packages?|"
    r"insurance|polic(?:y|ies)|claims?|benefits?|security|passwords?|passcodes?|verif\w*|sign[- ]?in|log[- ]?in|accounts?|"
    r"rsvps?|invit\w*|meetings?|attend\w*|confirm\w*|exams?|class(?:es)?|courses?|jury|court|legal|settlement|"
    r"prescriptions?|results?|doctors?|clinic|health|vaccin\w*|recalls?|outages?|urgent|important|action (?:required|needed)|"
    r"required|requires|respond|response|reply|warrant(?:y|ies)|visas?|passport|vote|voting|ballot|waitlist\w*|"
    r"last day|submit\w*|sign|signed|signature|forms?|documents?|is ready|are ready)\b", re.I)
# The same in a message's opening, where every ad says "order" or "account": only wording
# that is about the reader's own business.
_OWED = re.compile(
    r"\b(?:past|amount|payment|balance|now) due\b|\b(?:is|are|was) (?:now |over)?due\b|\boverdue\b|"
    r"\baction (?:is )?(?:required|needed)\b|\bdeadline\b|\blast day to\b|\bsubmit (?:the|this|your)\b|"
    r"\b(?:please|must|need to) (?:sign|return|complete|confirm|call)\b|\bready for (?:pick ?up|collection)\b|"
    r"\b(?:by|before|until) (?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|tomorrow|tonight)\b|"
    r"\byour (?:\w{1,20} )?(?:appointment|reservation|deposit|application|claim|"
    r"prescription|refund|interview|payment|invoice|bill|lease|flight|tickets?|enrollment|registration|policy)\b", re.I)
# A government, military or school address, in the US or elsewhere.
_AGENCY = re.compile(r"[.@](?:(?:edu|gov|mil|gob|gouv|gc|ac|nhs)(?:\.[a-z]{2,3})?|nhs\.uk|canada\.ca|admin\.ch|europa\.eu|(?:state|k12)\.[a-z.]{2,8})$", re.I)
# A mailing list's own subject tag: lowercase, no spaces ("[psychugrads]", "[cs-101]").
# A person's tag ("[URGENT]", "[Draft]") is not one.
_LIST_TAG = re.compile(r"^\s*(?:(?i:re|fwd?)\s*:\s*)*\[(?=[^\]]*[a-z])[a-z0-9._-]{3,40}\]")


def bulk_signals(row: dict) -> set[str]:
    """The independent signs that a row is mass mail, each counted once however
    many rules find it:
    "list_header" a List-Unsubscribe or List-Id header on the row;
    "unsubscribe" the mail app recorded an unsubscribe option (email_tools.mark_unsubscribe).
                  Receipts, class lists and application updates carry one too, so it stops a
                  reply and never hides mail: is_bulk does not count it;
    "promotions"  the mail app also filed it under Promotions, no school or agency sent it, and its
                  subject and opening name nothing the user could owe or lose
                  (_MATTERS, _OWED);
    "sender_brand" a company writing as itself from its mailing host (guard.brand_mailbox);
    "no_reply"    a no-reply mailbox (guard.no_reply_mailbox);
    "list_mailbox" a machine's or a list's own mailbox (guard.list_mailbox: notifications@, alerts@);
    "list_platform" a platform that sends only lists (guard.list_platform);
    "list_tag"    a mailing list's subject tag (_LIST_TAG);
    "notice"      a subscription confirmation, or a sign-in or code mail whose subject is withheld;
    "sender_local", "sender_domain", "sender_name" the sender's mailbox, domain or
                  display name reads as an organization's or a machine's (guard.sender_signs,
                  email_tools.is_machine_sender, the newsletter and promo sender rules);
    "esp"         a Message-ID minted by a marketing-email service;
    "footer"      a list footer in the message's own words;
    "promo"       a marketing or roll-up subject, or a social network's mail;
    "not_addressed" the user in neither To nor Cc (_sent_to_list)."""
    from service.assistant.daily_workspace import (_DIGEST_SUBJECT, _PROMO_SENDER, _PROMO_SUBJECT, _QUOTED_HISTORY,
                                                   _SUBSCRIBED_SUBJECT, _WITHHELD_AUTH_SUBJECT, display_name)
    from service.assistant.mail_gists import _list_footer
    from service.proactive.guard import (brand_mailbox, list_mailbox, list_platform, no_reply_mailbox,
                                         sender_signs)
    from service.tools.email_tools import (_BROADCAST_LOCAL, _ESP_MESSAGE_ID, _MARKETING_SUBJECT, _NEWSLETTER_RE,
                                           digest_category, is_broadcast, is_machine_sender)
    from service.tools.imessage_tools import redact_summary_codes
    address = _address(row)
    name = display_name(row.get("sender"), address)
    subject = str(row.get("subject") or "")
    signs = set()
    if any(str(row.get(key) or "").strip() for key in ("list_unsubscribe", "list_id")):
        signs.add("list_header")
    if row.get("unsubscribe"):
        signs.add("unsubscribe")
        if row.get("promotions") and not _school_sender(row) and not _AGENCY.search(address) \
                and not _MATTERS.search(subject) and not _OWED.search(str(row.get("body") or "")[:1500]):
            signs.add("promotions")
    if brand_mailbox(name, address):
        signs.add("sender_brand")
    if no_reply_mailbox(address):
        signs.add("no_reply")
    if list_platform(address):
        signs.add("list_platform")
    if list_mailbox(address) and "no_reply" not in signs:
        signs.add("list_mailbox")
    if _LIST_TAG.search(subject):
        signs.add("list_tag")
    if _SUBSCRIBED_SUBJECT.search(subject) or _WITHHELD_AUTH_SUBJECT.search(redact_summary_codes(subject)):
        signs.add("notice")
    # The sender's mailbox, domain and display name are separate signs: one alone
    # (support@acme.com, jane@apple.com, "Dana, Program Manager") is a hint only.
    local, _, domain = address.partition("@")
    shown = "" if "@" in name else name
    signs |= sender_signs(shown, address)
    for pattern in (_NEWSLETTER_RE, _PROMO_SENDER):
        if local and pattern.search(local + "@"):
            signs.add("sender_local")
        if domain and pattern.search("@" + domain):
            signs.add("sender_domain")
        if shown and pattern.search(shown):
            signs.add("sender_name")
    if local and is_machine_sender(local + "@"):
        signs.add("sender_local")
    if domain and is_machine_sender(domain):
        signs.add("sender_domain")
    if shown and is_machine_sender(shown):
        signs.add("sender_name")
    if is_broadcast(row) and not _ESP_MESSAGE_ID.search(str(row.get("message_id") or "")):
        signs.add("sender_local" if _BROADCAST_LOCAL.match(local) else "sender_domain")
    if _ESP_MESSAGE_ID.search(str(row.get("message_id") or "")):
        signs.add("esp")
    # A footer counts only in the message's own words: a person's reply that
    # quotes a newsletter ("Count me in!" above its "Unsubscribe") is not bulk.
    own = _QUOTED_HISTORY.split(str(row.get("body") or ""))[0]
    if re.search(r"\bunsubscribe\b|manage (?:your )?(?:email )?preferences|"
                 r"view (?:this email )?in (?:your )?browser|you(?:'|’)re receiving this", own, re.I) \
            or _list_footer(row):
        signs.add("footer")
    # A [tag] subject is no mark of a list by itself (_LIST_TAG): people write
    # "[URGENT] need your signature" and "Re: [Draft] paper intro".
    if (_MARKETING_SUBJECT.search(subject) or _PROMO_SUBJECT.search(subject) or _DIGEST_SUBJECT.search(subject)
            or _BODY_PROMO.search(own[:600]) or digest_category(row) == "social"):
        signs.add("promo")
    if _sent_to_list(row):
        signs.add("not_addressed")
    return signs


def is_bulk(signs: set[str]) -> bool:
    """Dropped as mass mail: a decisive sign, the mail app's own Promotions filing (which,
    unlike a decisive sign, leaves the user's own threads and people they know alone), or
    signs of two independent kinds
    (_SIGN_FAMILY: who sent it, what it says, whom it went to, a marketing
    service's Message-ID). One kind alone (a role mailbox at a brand's domain, a
    blind copy, a pasted footer) is not enough: a false positive costs a glance,
    a dropped person costs trust."""
    return bool(signs & DECISIVE_BULK) or "promotions" in signs \
        or len({_SIGN_FAMILY.get(s, s) for s in signs - {"unsubscribe"}}) >= 2


def bulk_mail(row: dict) -> bool:
    """Newsletters, alerts, promos and organizations' mass mail: never a card."""
    return is_bulk(bulk_signals(row))


def _deadline(row: dict) -> bool:
    from service.proactive.triage import _DEADLINE
    from service.proactive.guard import normalize_slang
    return bool(_DEADLINE.search(normalize_slang(f"{row.get('subject') or ''} {row.get('body') or ''}")))


def _school_sender(row: dict) -> bool:
    """A course system (Canvas, Ed, Gradescope…) or a school's own domain."""
    from service.tools.email_tools import _COURSE_RE
    address = _address(row)
    domain = address.rpartition("@")[2]
    return is_school_domain(domain) or bool(_COURSE_RE.search(domain) or _COURSE_RE.search(str(row.get("sender") or "")))


def school_mail(row: dict) -> bool:
    """School mail: digest_category's "school", or its "attention" for a course
    system's own action mail ("Reminder: Quiz 2 on 10/23"), which it files
    under attention, not school, and so used to be dropped."""
    try:
        from service.tools.email_tools import digest_category
        category = digest_category(row)
        return category == "school" or (category == "attention" and _school_sender(row))
    except Exception:  # noqa: BLE001
        return False


# A course's own action wording, read from the subject and the current body's
# lead: "attendance required", "Makeup Quiz 2", "Practice Midterm (10/26)".
_SCHOOL_ACTION = re.compile(
    r"\b(?:due|deadline|grade[sd]?|exams?|midterms?|finals? exam|quiz(?:zes)?|action required|required|mandatory|"
    r"reminder|assignments?|homework|hw ?\d+|pa ?\d+|lab ?\d+|problem set|pset|worksheet|submit|extension|"
    r"makeup|retake|attendance)\b", re.I)
# A submission receipt is the user's own finished work, not something to do.
_SCHOOL_RECEIPT = re.compile(r"\bsuccessfully submitted\b|\bsubmission (?:received|confirm\w*)\b|"
                             r"\byou(?:'|’)ve (?:successfully )?submitted\b", re.I)


def school_action(row: dict) -> bool:
    """School mail that asks for something: a deadline, or a course's own
    action wording. A submission receipt never counts."""
    from service.assistant.daily_workspace import _QUOTED_HISTORY
    subject = str(row.get("subject") or "")
    if _SCHOOL_RECEIPT.search(subject):
        return False
    lead = _QUOTED_HISTORY.split(str(row.get("body") or ""))[0][:600]
    return _deadline(row) or bool(_SCHOOL_ACTION.search(f"{subject} {lead}"))


# Automated mail that is still about the user's own business: an appointment, a
# bill that is due, an application's status, an account at its limit. Subject
# only, and never from a marketing, newsletter, job-alert or social sender.
_PERSONAL_NOTICE = re.compile(
    r"\b(?:payment|bill|invoice|balance|rent|tuition|premium)\b[^.!?]{0,30}\b(?:is |was )?(?:due|overdue|past due)\b|"
    r"\bpast due\b|\bpayment reminder\b|\bautopay (?:failed|scheduled)\b|"
    r"\bappointment\b[^.!?]{0,30}\b(?:confirm\w*|reminder|scheduled|rescheduled|cancel\w*|tomorrow|today)\b|"
    r"\b(?:confirm|reminder:?|upcoming|your) (?:\w+ )?appointment\b|"
    r"\b(?:your )?application\b[^.!?]{0,30}\b(?:status|update|received|decision|next steps|under review|"
    r"incomplete|was submitted)\b|\binterview (?:invitation|request|scheduled|confirm\w*)\b|\boffer letter\b|"
    r"\b(?:job|employment|internship) offer\b|\boffer of (?:employment|admission)\b|"
    r"\b(?:you(?:'|’)ve|you have) used \d{2,3}% of\b|\bstorage (?:is )?(?:almost )?full\b|"
    r"\b(?:quota|limit) (?:reached|exceeded)\b", re.I)


_JOB_OFFER = re.compile(r"\boffer letter\b|\b(?:job|employment|internship) offer\b|"
                        r"\boffer of (?:employment|admission)\b", re.I)


def personal_notice(row: dict) -> bool:
    from service.assistant.daily_workspace import _PROMO_SENDER, _PROMO_SUBJECT
    from service.tools.email_tools import (_MARKETING_SUBJECT, _NEWSLETTER_RE, _SOCIAL_RE, _CRITICAL_PROMO,
                                           is_broadcast)
    subject = str(row.get("subject") or "")
    if not _PERSONAL_NOTICE.search(subject):
        return False
    identity = f"{row.get('sender') or ''} {_address(row)}"
    # A job offer comes from a recruiter's mailbox (recruiting@, careers@), which reads as
    # a job-board sender: for an offer only the subject's own promo words rule it out.
    offer = bool(_JOB_OFFER.search(subject))
    return not (_MARKETING_SUBJECT.search(subject) or _CRITICAL_PROMO.search(subject) or _PROMO_SUBJECT.search(subject)
                or _NEWSLETTER_RE.search(identity) or (_PROMO_SENDER.search(identity) and not offer)
                or _SOCIAL_RE.search(identity) or is_broadcast(row))


# A collaborator's comment in a shared Google doc arrives from Google's
# no-reply address under the person's name: a person's words, not a notice.
# A notice that only says a comment was resolved asks nothing.
_DOC_COMMENT_SENDER = re.compile(r"^comments-noreply@docs\.google\.com$", re.I)
_DOC_RESOLVED_ONLY = re.compile(r"\bresolved a comment\b", re.I)
_DOC_NEW = re.compile(r"\bnew activity\b|\bmentioned you\b|\bassigned (?:you|to you)\b|\breplied to\b|\badded a comment\b",
                      re.I)
_DOC_APP = re.compile(r"\s*\((?:google )?(?:docs|sheets|slides|drive|forms)\)\s*$", re.I)


def doc_comment(row: dict) -> bool:
    if not _DOC_COMMENT_SENDER.match(_address(row)):
        return False
    body = str(row.get("body") or "")
    return not (_DOC_RESOLVED_ONLY.search(body) and not _DOC_NEW.search(body))


# A government, university or department sender (the registrar, financial aid, a
# city office): bulk by its form, but its deadlines and requests are the user's own.
_INSTITUTION_NAME = re.compile(r"\b(?:university|college|school|department|dept|office|registrar|bursar|"
                               r"financial aid|admissions|advising|advisors?|student services|city of|county|"
                               r"state of|court|clerk)\b", re.I)


def institution_notice(row: dict) -> bool:
    """A .gov/.edu/.mil sender, or a university or government office by name,
    whose subject or opening asks for something (a deadline, an action, the
    user's own appointment or application). Never a promotion or a newsletter."""
    from service.assistant.daily_workspace import _PROMO_SUBJECT, _QUOTED_HISTORY
    from service.tools.email_tools import _INSTITUTION_DOMAIN, _MARKETING_SUBJECT, _NEWSLETTER_RE
    if odd_sender(row):
        return False                      # a name dressed up as someone else's address vouches for nothing
    address = _address(row)
    # The display name only, never an address written into it ("x <a@school.edu>").
    sender = re.sub(r"<[^>]*>|\S+@\S+", " ", str(row.get("sender") or ""))
    subject = str(row.get("subject") or "")
    if not (_INSTITUTION_DOMAIN.search(address.rpartition("@")[2]) or _INSTITUTION_NAME.search(sender)):
        return False
    if _MARKETING_SUBJECT.search(subject) or _PROMO_SUBJECT.search(subject) or _NEWSLETTER_RE.search(subject):
        return False
    lead = _QUOTED_HISTORY.split(str(row.get("body") or ""))[0][:600]
    return (_deadline(row) or bool(_SCHOOL_ACTION.search(f"{subject} {lead}"))
            or bool(_PERSONAL_NOTICE.search(subject)))


# Automated mail about the user's own money, travel, health, civic duty or home that
# must be seen whoever sent it: a fraud alert, a cancelled flight, a message in a
# patient portal, a jury summons, a lease to renew. Read from the subject and the
# opening of the message's own words.
_URGENT_NOTICE = re.compile(
    r"\bfraud (?:alert|prevention|department)\b|\b(?:suspicious|unusual|unauthori[sz]ed|fraudulent) "
    r"(?:activity|charges?|transactions?|purchases?)\b|\bdid you (?:make|authori[sz]e|use your card)\b|"
    r"\bconfirm (?:this|a|your recent) (?:transaction|purchase|charge)\b|"
    r"\b(?:flight|trip|reservation|booking|train)\b[^.!?\n]{0,40}\b(?:cancel(?:l?ed|lation)|delayed|"
    r"schedule change|rebooked|changed)\b|\b(?:cancel(?:l?ed|lation)|delay|schedule change)\b[^.!?\n]{0,20}\b"
    r"(?:to your |of your )?(?:flight|trip)\b|\bgate change\b|"
    r"\bpatient portal\b|\b(?:mychart|my chart)\b|\bnew (?:secure )?message from (?:your )?(?:doctor|provider|"
    r"care team|clinic)\b|\b(?:test|lab) results?\b[^.!?\n]{0,30}\b(?:available|ready|posted)\b|"
    r"\bjury (?:summons|duty|service)\b|\bsummons\b|"
    r"\blease (?:renewal|expir\w*|is up|ends?)\b|\brenew (?:your|the) lease\b|\brent increase\b|\bnotice to (?:vacate|quit)\b",
    re.I)
# A sales subject: narrower than _MARKETING_SUBJECT, whose "offer" would rule out a lease renewal offer.
_URGENT_PROMO = re.compile(r"\b(?:sale|deals?|discount|coupon|save \d|\d+% off|shop now|new arrivals|limited time|"
                           r"webinar|sweepstakes|giveaway)\b", re.I)


def urgent_notice(row: dict) -> bool:
    """_URGENT_NOTICE in the subject or the opening of the message's own words,
    from any sender; never a sales or a newsletter's subject."""
    from service.assistant.daily_workspace import _QUOTED_HISTORY
    from service.tools.email_tools import _NEWSLETTER_RE
    subject = str(row.get("subject") or "")
    if _URGENT_PROMO.search(subject) or _NEWSLETTER_RE.search(subject):
        return False
    lead = _QUOTED_HISTORY.split(str(row.get("body") or ""))[0][:600]
    return bool(_URGENT_NOTICE.search(f"{subject}\n{lead}"))


def recall_reason(row: dict) -> str | None:
    """Why automated mail that the bulk filters drop is still read: "school"
    (a course or the school asking for something), "notice" (the user's own
    appointment, bill, application, job offer or account, a government or
    university office asking for something, or an urgent notice: a fraud alert,
    a travel change, a patient-portal message, a jury summons, a lease renewal),
    "doc_comment" (a person's comment in a shared doc). None for everything else.
    A recalled item is shown to the user, never treated as a person: nothing is
    done on its own from it (followups and auto-add need `person`)."""
    try:
        if school_mail(row) and school_action(row):
            return "school"
        if doc_comment(row):
            return "doc_comment"
        if personal_notice(row) or institution_notice(row) or urgent_notice(row):
            return "notice"
    except Exception:  # noqa: BLE001 — a classifier failure recalls nothing
        return None
    return None


# A course system's roll-up ("Recent Canvas Notifications") lists each item with
# its own due line: "Assignment Created - Worksheet 3, Statistics … due: Oct 25 at 11:59pm".
_DIGEST_ENTRY = re.compile(
    r"^[ \t]*(?:Assignment|Quiz|Discussion|Exam)\s+(?P<verb>Created|Updated|Due Date Changed)\s*[-:–]\s*"
    r"(?P<name>[^\n]{3,140}?)\s*\n(?:[ \t]*\n)*[ \t]*due:\s*(?P<due>[^\n]{3,40}?)\s*$", re.I | re.M)


def digest_entries(row: dict, *, now: float, tz: str) -> list[dict] | None:
    """For a course roll-up, its entries still due after `now`, soonest first,
    as {name, due_phrase, due_ts, has_clock}; None when the mail is no roll-up."""
    from service.assistant.daily_workspace import _DIGEST_SUBJECT
    from service.proactive.guard import resolve_due
    from service.tools.imessage_tools import redact_summary_codes
    if not (_school_sender(row) and _DIGEST_SUBJECT.search(str(row.get("subject") or ""))):
        return None
    found = list(_DIGEST_ENTRY.finditer(str(row.get("body") or "")))
    if not found:
        return None
    # One entry per item, its latest word: "Due Date Changed" replaces the date
    # an item was created with ("HW3 … due: Apr 29" then "… changed … due: Oct 26").
    latest: dict[str, tuple[bool, str, str]] = {}
    for match in found:
        name = clean(re.sub(r"\s+,", ",", match.group("name")), 120).strip(" ,-")
        phrase = clean(match.group("due"), 40)
        if not name or redact_summary_codes(name) != name:
            continue
        changed = match.group("verb").casefold() == "due date changed"
        key = name.casefold()
        if key in latest and latest[key][0] and not changed:
            continue
        latest[key] = (changed, name, phrase)
    entries = []
    for _changed, name, phrase in latest.values():
        if re.search(r"no due date", phrase, re.I):
            continue
        due_ts, _, has_clock = resolve_due(phrase, float(row["ts"]), tz)
        if due_ts is None or due_ts <= now:
            continue
        entries.append(dict(name=name, due_phrase=phrase, due_ts=due_ts, has_clock=has_clock))
    entries.sort(key=lambda e: e["due_ts"])
    return entries


def shown_title(subject: str, who: str, *, school: bool = False) -> str:
    """The subject as a thread title, never the privacy stand-in itself: a
    withheld subject ("Private details omitted.") is named by its class and
    sender instead ("Gradescope: new course update")."""
    from service.assistant.daily_workspace import _PLACEHOLDER_KINDS
    text = str(subject or "")
    tail = text.rpartition(": ")[2] if ": " in text else text
    for pattern, kind in _PLACEHOLDER_KINDS:
        if pattern.search(tail):
            noun = "security notice" if kind == "security" else re.sub(r"^(?:an?|the) ", "", kind)
            if noun == "email":
                noun = "course update" if school else "email"
            return f"{who}: new {noun}" if who else f"New {noun}"
    return text


MAX_FORWARD = 400          # a forwarded message's own body, under its own cap
_FORWARD_MARK = re.compile(r"(?im)^[ \t]*+(?:-{2,}+ *Forwarded message *-{2,}+|Begin forwarded message:)[ \t\r]*$")
_QUOTE_LINE = re.compile(r"^[ \t]*+(?:>|&gt;)")
_ATTRIBUTION = re.compile(r"(?i)^\s*(?:on|am|le|el)\b[^\n]{0,400}\b(?:wrote|schrieb|a écrit|escribió)\s*:?\s*$")
_FORWARD_HEADER = re.compile(r"(?i)^\s*\*{0,2}(?:from|date|sent|to|cc|subject)\s*:")


def own_words(body: str) -> tuple[str, bool]:
    """(the message's own words, whether more than the top of the body was kept).

    The top of the body, above its quoted history, as before. Two more:
    - an inline reply ("> question" then the answer, in turns) whose top is only
      a greeting keeps every line that isn't quoted;
    - a forward keeps the forwarded message's body under MAX_FORWARD, after the
      sender's own note, marked as forwarded.
    Recovered words are not the sender's newest words at a known time, so the
    caller never acts on them without a tap (body_ts)."""
    from service.assistant.daily_workspace import _QUOTED_HISTORY
    body = str(body or "")
    top = _QUOTED_HISTORY.split(body)[0]
    recovered = False
    cut = _FORWARD_MARK.search(body)
    scope = (body[:cut.start()] if cut else body).splitlines()
    quoted = [i for i, line in enumerate(scope) if _QUOTE_LINE.match(line)]
    # Inline only when the sender answers BELOW a quoted line; a top-post with
    # its history quoted underneath keeps just its top.
    below = [line for line in scope[quoted[0] + 1:] if line.strip() and not _QUOTE_LINE.match(line)] if quoted else []
    if len(top.strip()) < 40 and below:
        answers = [line for line in scope[:quoted[0]] if line.strip() and not _ATTRIBUTION.match(line)
                   and not _HISTORY_HINT.search(line)] + [line for line in below if not _ATTRIBUTION.match(line)]
        joined = "\n".join(answers).strip()
        if len(joined) > len(top.strip()):
            top, recovered = joined, True
    forward = _FORWARD_MARK.search(body)
    if forward:
        rest = body[forward.end():].splitlines()
        while rest and (not rest[0].strip() or _FORWARD_HEADER.match(rest[0])):
            rest.pop(0)
        inner = clean("\n".join(line for line in rest if not _QUOTE_LINE.match(line)), MAX_FORWARD * 2)
        if inner:
            inner = inner[:MAX_FORWARD].rsplit(" ", 1)[0] + "…" if len(inner) > MAX_FORWARD else inner
            top = (top.strip() + "\n" if top.strip() else "") + "[Forwarded] " + inner
            recovered = True
    return top, recovered


def _bounded(text: str, limit: int) -> str:
    """`text` within `limit`, keeping its start and its end: a question in the last
    paragraph is the ask, so a long body is never cut from the end alone."""
    if len(text) <= limit:
        return text
    tail_room = limit // 3
    head = text[:limit - tail_room - 3].rsplit(" ", 1)[0]
    tail = text[-tail_room:]
    tail = tail.split(" ", 1)[1] if " " in tail else tail
    return head + " … " + tail


def reading_on_device() -> bool:
    """True only when the Brief's model calls (triage, the judge, drafts: the
    fast role, cycle.resident_reply) run on Harbor's own engine on this Mac.
    Only then do items carry text with just secret values masked; otherwise
    (a remote-only profile, "Everything", a non-local endpoint, or any doubt)
    they keep the strict redaction the cloud always got. Fails closed."""
    try:
        from service.config.endpoints import role_target
        from service.inference.remote_policy import remote_only_profile
        if remote_only_profile() is not None:
            return False
        target = role_target("fast")
        return bool(target.endpoint.managed and target.endpoint.name == "local")
    except Exception:  # noqa: BLE001 — unknown routing reads as off this Mac
        return False


def _excerpt(row: dict, *, strict: bool = True) -> str:
    """The message's own words (own_words), bounded at both ends. `strict` (what
    is shown: quotes) uses the display redaction; the on-device reading (item
    text for triage, the judge and drafts) masks only secret values
    (imessage_tools.redact_secret_values)."""
    from service.tools.imessage_tools import redact_secret_values, redact_summary_codes
    from service.proactive.guard import mend_run_on
    body, _recovered = own_words(str(row.get("body") or ""))
    # Mail's cached text can lose a paragraph break ("instructors.You can"): put the space back.
    text = mend_run_on(clean((redact_summary_codes if strict else redact_secret_values)(body), 4000))
    return _bounded(text, MAX_EXCERPT)


def fit_newest(head: str, blocks: list[str], limit: int) -> tuple[str, int]:
    """(text, first kept block index): `head` and as many of the NEWEST blocks as
    fit in `limit`, oldest dropped whole. The newest is always kept, held to the
    room left at both its ends. Never a slice of the joined string from the end."""
    kept = len(blocks)
    while kept > 1 and len(head) + sum(len(b) + 1 for b in blocks[-kept:]) > limit:
        kept -= 1
    first = len(blocks) - kept
    shown = list(blocks[first:])
    if shown and len(head) + sum(len(b) + 1 for b in shown) > limit:
        room = max(40, limit - len(head) - sum(len(b) + 1 for b in shown[:-1]) - 1)
        header, _, body = shown[-1].partition(":\n")
        if body:
            shown[-1] = header + ":\n" + _bounded(body, max(20, room - len(header) - 2))
        else:
            shown[-1] = _bounded(shown[-1], room)
    return head + "\n".join(shown), first


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    return [clean(p, 300) for p in parts if len(clean(p)) >= 3]


# --- when the newest message's own words arrived (autoadd.acting.allows) -------------------
#
# The newest message's body is cut at its quoted history (_QUOTED_HISTORY), but a
# cut can miss history: an unmarked quote, HTML turned into text, a client whose
# header block the pattern does not know. Two checks follow it. A sentence that
# also appears in an EARLIER message in view takes that message's time (its word
# 3-grams, hashed: no extra mail text is kept on the item). A body whose history
# still can't be told apart has no known time at all, so nothing in it is ever
# acted on without a tap.

GRAM_N = 3
MAX_GRAMS = 200            # per earlier message, from its start (its own words come first)
MAX_EARLIER = 4            # earlier in-view messages kept per item
# What is left of quoted history after the cut: a header line, an attribution, a
# separator, a quote mark (also as HTML text). Any of these: the body's time is unknown.
# Linear on hostile bodies, like _QUOTED_HISTORY: a line start takes only [ \t]
# (possessively), and a header's value may sit on the next line, but only one.
_HISTORY_HINT = re.compile(
    r"(?im)^[ \t]*+(?:\*{0,2}(?:from|sent|von|de|da|envoyé|gesendet)[ \t]*:\*{0,2}[ \t]*(?:\r?\n[ \t]*)?\S"
    r"[^\n]*?(?:@|\[mailto:|\bsent\b)|"
    r"\*{0,2}sent[ \t]*:\*{0,2}[ \t]*(?:\r?\n[ \t]*)?\S|"
    r"(?:>|&gt;|\|)|--[^\n]*?(?:forwarded|original|reply)|_{8,}+[ \t\r]*$|"
    r"(?:on|am|le|el)\b[^\n]*?\b(?:wrote|schrieb|a écrit|escribió)[ \t]*:?[ \t\r]*$)"
    r"|\b(?:wrote|schrieb|a écrit|escribió)[ \t]*:[ \t\r]*$")
_HEADER_LINE = re.compile(r"(?im)^[ \t]*+\*{0,2}(?:from|sent|to|cc|date|subject)[ \t]*:\*{0,2}[ \t]*(?:\r?\n[ \t]*)?\S")
# Quoting anywhere in the raw body: the message is a reply or a forward.
_QUOTING = re.compile(r"(?m)^[ \t]*+(?:>|&gt;)")


def quote_grams(text: str) -> list[str]:
    """The hashed word 3-grams of `text`, in order, de-duplicated: compared by
    autoadd against a candidate sentence, never shown or sent anywhere."""
    words = re.findall(r"[a-z0-9]+", str(text or "").casefold())
    out, seen = [], set()
    for i in range(max(0, len(words) - GRAM_N + 1)):
        digest = hashlib.blake2b(" ".join(words[i:i + GRAM_N]).encode(), digest_size=4).hexdigest()
        if digest not in seen:
            seen.add(digest)
            out.append(digest)
    return out


def _history_unclear(row: dict, cut: str) -> bool:
    """The body's own words can't be told apart from its quoted history: a
    header-looking or attribution line, a separator or a quote mark survived the cut."""
    if _HISTORY_HINT.search(cut):
        return True
    return len(_HEADER_LINE.findall(cut)) >= 2


def _is_reply(row: dict) -> bool:
    """The message itself is a reply or a forward: its own subject has a prefix,
    or its raw body quotes something."""
    return is_reply_subject(row.get("subject")) or bool(_QUOTING.search(str(row.get("body") or "")))


def _subject_ts(messages: list[dict]) -> float | None:
    """The arrival of the earliest in-view message whose own subject has no
    reply/forward prefix: when the subject's words were first written. None when
    every message in view is a "Re:"/"Fwd:" of something older."""
    firsts = [float(m["ts"]) for m in messages if not is_reply_subject(m.get("subject"))]
    return min(firsts) if firsts else None


def _body_timing(messages: list[dict], newest: dict | None) -> dict:
    """{"body_ts", "mail_earlier"} for the newest incoming message shown in the
    item's text. body_ts is that message's arrival, or None when its own words
    can't be told apart from history it carries: a history line survived the
    cut, or it is a reply/forward and nothing earlier in the thread is in view
    to compare its sentences with. mail_earlier is [[ts, grams]] for up to
    MAX_EARLIER in-view messages before it (any sender, the user's included)."""
    if newest is None:
        return {"body_ts": None, "mail_earlier": []}
    from service.assistant.daily_workspace import _QUOTED_HISTORY
    from service.tools.imessage_tools import redact_summary_codes
    index = next(i for i, m in enumerate(messages) if m is newest)
    earlier = messages[:index]
    body = str(newest.get("body") or "")
    cut = _QUOTED_HISTORY.split(body)[0]
    unclear = _history_unclear(newest, cut) or (_is_reply(newest) and not earlier)
    kept = [[float(m["ts"]), quote_grams(redact_summary_codes(str(m.get("body") or "")))[:MAX_GRAMS]]
            for m in earlier[-MAX_EARLIER:]]
    return {"body_ts": None if unclear else float(newest["ts"]), "mail_earlier": kept}


def mail_items(rows: list[dict], *, mine: set[str], now: float, tz: str,
               linked: set[str] | None = None, own: str | None = None,
               counts: dict | None = None, sent: list[dict] | None = None,
               on_device: bool | None = None,
               known_ids: dict[str, str] | set[str] | None = None) -> list[dict]:
    """One item per thread (account + bare subject), newest first. Threads made
    only of mass mail, or only of the user's own mail, are left out. `sent`
    (the user's own sent mail, sent_rows) marks a thread answered elsewhere.
    `on_device` (reading_on_device() by default): False keeps item text strictly
    redacted, for a model off this Mac. `known_ids` (known_item_ids()): the ids the
    last cycle had, with the sender each was about when on record, so a
    conversation keeps its id when the order under its subject changes."""
    on_device = reading_on_device() if on_device is None else on_device
    last_ids = known_ids if isinstance(known_ids, dict) else dict.fromkeys(known_ids or (), "")
    from service.proactive.triage import raw_secret
    from service.tools.email_tools import critical_account_mail, critical_mail_title
    from service.tools.imessage_tools import redact_summary_codes
    from service.proactive import mail_known
    linked = gmail_accounts() if linked is None else linked
    own = own_account() if own is None else own
    rows = sorted(rows, key=lambda r: r["ts"])
    # The same message synced through two accounts can lack, in one copy, what marks
    # it as list mail (its Message-ID): copies, by sender address and subject, share signs.
    copy = lambda r: ((r.get("sender_address") or "").casefold(), str(r.get("subject") or "").strip().casefold())
    signs_of: dict[int, set[str]] = {id(r): bulk_signals(r) for r in rows}
    by_copy: dict[tuple, set[str]] = {}
    for row in rows:
        if copy(row) != ("", ""):
            by_copy.setdefault(copy(row), set()).update(signs_of[id(row)] - _OWN_SIGNS)
    for row in rows:
        signs_of[id(row)] |= by_copy.get(copy(row), set())
    # Whom the user already knows: a saved contact, or someone their own Sent mail
    # went to before the message arrived. Their mail is never sender-filtered.
    contacts = mail_known.read_contact_addresses()
    sent_list = list(sent or [])

    def known(row: dict) -> bool:
        if odd_sender(row):
            return False                  # a dressed-up sender vouches for nobody
        return mail_known.known(_address(row), before_ts=row["ts"], sent_rows=sent_list, sent_fresh=True,
                                contact_addresses=contacts, mine=mine)[0]

    threads: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        subject = clean(row.get("subject"), 200)
        # A message with no subject (photos from a phone, a quick note) is its own
        # thread, keyed by its sender and Message-ID.
        key = bare_subject(subject).casefold() if subject else \
            "\x00no subject:" + _address(row) + ":" + (_message_key(row) or str(row["ts"]))
        # The bucket is part of the key: a Mail.app copy and a Google-fetched
        # copy under one address never merge into one thread.
        threads.setdefault((mail_account(row, linked=linked, own=own), str(row.get("account") or ""), key),
                           []).append(row)
    zone = ZoneInfo(tz)
    items = []
    # Different people writing under one subject ("Question", "Hello") are
    # different conversations: a reply to one never answers the other.
    split = []
    for (bucket, account, thread_subject), messages in threads.items():
        parts = split_threads(messages, mine)
        people_of = [set().union(*(_participants(m, mine) for m in part)) for part in parts]
        tags = ["|" + ",".join(sorted(people)) for people in people_of]
        for n, part in enumerate(parts):
            # The first conversation keeps the subject's id; another is told apart by its people.
            # The first one's own tag is kept aside: told apart last cycle, it keeps that id below
            # when an older conversation under the subject has left the window.
            people = tags[0] if n == 0 and tags[0] not in tags[1:] else ""
            split.append(((bucket, account, thread_subject), n, "" if n == 0 else tags[n], part, people,
                          people_of[n]))

    def held(account: str, id_subject: str, thread_subject: str, tag: str) -> str | None:
        """The id a conversation under this tag had last cycle, if any."""
        for item_key in ("mail:" + _digest(account, id_subject + tag),
                         "mail:" + _digest(account, "critical", thread_subject + tag)):
            if item_key in last_ids:
                return item_key
        return None

    # Subjects whose first conversation took the id its people had last cycle: the
    # subject's own id is free for the conversation that held it.
    released: set[tuple[str, str, str]] = set()
    for (bucket, account, thread_subject), n, split_tag, messages, people_tag, part_people in split:
        incoming = [m for m in messages if not _is_mine(m, mine)]
        if not incoming:
            continue
        user_wrote = any(_is_mine(m, mine) for m in messages)
        # A person wrote, or a school sent something with a deadline: anything
        # else (newsletters, job alerts, launches, campaigns) is not read at all.
        # A thread the user wrote in, and mail from someone they know, is never
        # filtered by its sender: a support agent asking for an order number on
        # the user's own ticket is a person.
        # Never a decisive sign (a no-reply mailbox is no person, even one saved in
        # Contacts), and a critical account alert keeps its own fixed-sentence path.
        # Mail with one sign of mass mail that also reads as an organization's own
        # notice (a course system's reminder, a bill) is read as that notice below.
        people = [m for m in incoming
                  if ((user_wrote or known(m)) and not signs_of[id(m)] & DECISIVE_BULK
                      and not critical_account_mail(m))
                  or not (is_bulk(signs_of[id(m)]) or (signs_of[id(m)] and recall_reason(m)))]
        # Automated mail that still needs the user: a course's own action mail,
        # their appointment, bill or application, a collaborator's doc comment.
        recalled = [] if people else [m for m in incoming if recall_reason(m)]
        # A critical account alert (an exposed secret, a new sign-in, a failed
        # payment) is machine mail that still matters: it skips the bulk filters.
        # Never from Junk: an alert's sender there is unproven, and it would be announced.
        critical = [] if people else [m for m in incoming if critical_account_mail(m) and not m.get("junk")]
        entries = None
        if recalled and not critical:
            # A course roll-up counts only for what in it is still due: its
            # past entries ("due: Oct 19") are no card, and it is named by them.
            entries = digest_entries(recalled[-1], now=now, tz=tz)
            if entries == []:
                recalled = []
        if counts is not None:
            used = {id(m) for m in people + recalled + critical}
            dropped = [m for m in incoming if id(m) not in used]
            tally(counts, bucket, mail=len(incoming), filtered=len(dropped))
            for m in dropped:
                note_filtered(counts, bucket, _filtered_mail_entry(m, account))
        if not people and not recalled and not critical:
            continue
        last_in = (people or critical or recalled)[-1]
        # From Junk (a known sender's mail a spam filter caught): shown, never acted on,
        # announced or drafted for (autoadd, followups, urgent_notice check `junk`).
        junk = bool(last_in.get("junk"))
        reason = None if people or critical else recall_reason(last_in)
        # Messages are in time order (rows were sorted by ts): the newest is last, so
        # an incoming message that arrived after the user's reply is never "replied".
        last = messages[-1]
        replied = _is_mine(last, mine) and last["ts"] >= last_in["ts"]
        if not replied and sent:
            replied = answered_by_sent(sent, account=account, subject=str(last_in.get("subject") or ""),
                                       message_id=str(last_in.get("message_id") or ""), after=float(last_in["ts"]),
                                       sender=_address(last_in))
        raw_subject = redact_summary_codes(clean(last_in.get("subject"), 200))
        who = shown_sender(last_in)
        # Any row of the thread, the ones posing as the user included; a row with no
        # real address at all is as untrustworthy as one dressed up.
        odd = any(odd_sender(m) or not _address(m) for m in messages)
        shown_signs = sorted(signs_of[id(people[-1])]) if people else []
        if _KNOWN_IGNORES & set(shown_signs) and known(people[-1]):
            # Someone the user knows, writing through a list or a mailing tool, can be answered.
            shown_signs = [sign for sign in shown_signs if sign not in _KNOWN_IGNORES]
        if reason == "doc_comment":
            who = _DOC_APP.sub("", who).strip() or who
        subject = shown_title(raw_subject, who, school=reason == "school" or school_mail(last_in)) or NO_SUBJECT
        # Whether the source itself, before redaction, carries a real secret.
        secret = any(raw_secret(f"{m.get('subject') or ''}\n{m.get('body') or ''}") for m in messages[-3:])
        # A withheld subject is keyed by the raw thread subject, so two threads
        # whose subjects redact alike stay separate items.
        id_subject = bare_subject(raw_subject).casefold() if subject == raw_subject else "withheld:" + thread_subject
        # Told apart by its people last cycle, a conversation keeps that id now that it is
        # its subject's first: its dismissal, cleared row and done mark still match.
        thread = (bucket, account, thread_subject)
        if n == 0 and people_tag and held(account, id_subject, thread_subject, people_tag):
            split_tag = people_tag
            released.add(thread)
        elif n and thread in released and not held(account, id_subject, thread_subject, split_tag):
            # The conversation that had the subject's own id, now behind the one above (its
            # oldest mail left the window), keeps it too. Only one does, and only the one
            # whose sender it was about, when that is on record: a new conversation never
            # takes over another's dismissal.
            bare = held(account, id_subject, thread_subject, "")
            if bare is not None and (not last_ids[bare] or last_ids[bare] in part_people):
                split_tag = ""
                released.discard(thread)
        item_id = "mail:" + _digest(account, id_subject + split_tag)
        ref = {"kind": "email", "message_id": str(last_in.get("message_id") or ""), "account": account,
               "account_id": str(last_in.get("account_id") or ""), "to": _address(last_in),
               "subject": raw_subject, "has_body": bool(last_in.get("body"))}
        if critical:
            # Only a fixed sentence built from the sender and the alert's class:
            # no body, no subject words, no code, token or link reaches the
            # model, the card or the to-do.
            title = critical_mail_title(last_in, critical_account_mail(last_in))
            text = f"Subject: {title}"
            # Keyed by the raw thread subject: alerts whose subjects redact to the
            # same stand-in ("Private details omitted.") stay separate items.
            items.append(dict(id="mail:" + _digest(account, "critical", thread_subject + split_tag), source="mail",
                              account=bucket, raw_account=account, who=who, title=title, text=text, lines=[], received_ts=float(last_in["ts"]),
                              replied=replied, ref=ref, reply_ref=reply_ref_for_row(last_in),
                              unread=last_in.get("unread"), person=False, critical=True, secret=secret,
                              user_wrote=any(_is_mine(m, mine) for m in messages),
                              hash=_digest(text, replied, last_in["ts"])))
            continue
        if entries:
            # Only the roll-up's entries still due, one line each, by code.
            lines = [f"{e['name']} is due {e['due_phrase']}" for e in entries[:8]]
            title = f"{who}: {len(entries)} item{'s' if len(entries) != 1 else ''} due soon"
            text = (f"Subject: {title}\n" + "\n".join(lines))[:MAX_ITEM_CHARS]
            items.append(dict(id=item_id, source="mail", account=bucket, raw_account=account, who=who, title=title,
                              text=text, lines=lines, received_ts=float(last_in["ts"]), replied=replied, ref=ref,
                              reply_ref=None if junk else reply_ref_for_row(last_in), unread=last_in.get("unread"), person=False,
                              secret=secret, user_wrote=False, recall="school", digest=True,
                              **({"junk": True, "folder": "Junk"} if junk else {}),
                              entries=[{k: e[k] for k in ("name", "due_phrase")} for e in entries[:8]],
                              hash=_digest(text, replied)))
            continue
        blocks, quotes, block_rows = [], [subject], []
        head = f"Subject: {subject}\n"
        recovered_rows = set()
        for message in messages[-3:]:
            from_user = _is_mine(message, mine)
            speaker = "You (the user)" if from_user else shown_sender(message)
            if not from_user and reason == "doc_comment":
                speaker = _DOC_APP.sub("", speaker).strip() or speaker
            stamp = datetime.fromtimestamp(message["ts"], zone).strftime("%a %b %-d %-I:%M %p")
            excerpt = _excerpt(message) if message.get("body") else ""
            # What the on-device model reads: only secret values masked.
            reading = _excerpt(message, strict=not on_device) if message.get("body") else ""
            if message.get("body") and own_words(str(message.get("body") or ""))[1]:
                recovered_rows.add(id(message))
            header = f"From {speaker} · {stamp}:\n"
            blocks.append(header + (reading or "(subject only)"))
            block_rows.append(message)
            if not from_user and excerpt:
                quotes.extend(_sentences(excerpt))
        # The newest message is the one being answered: oldest blocks go first.
        text, first = fit_newest(head, blocks, MAX_ITEM_CHARS)
        shown_in = [m for m in block_rows[first:] if not _is_mine(m, mine)]
        timing = _body_timing(messages, shown_in[-1] if shown_in else None)
        if shown_in and id(shown_in[-1]) in recovered_rows:
            # Its words in the text include an inline reply's turns or a forward:
            # not the sender's newest words at a known time, so nothing acts on
            # them without a tap.
            timing["body_ts"] = None
        timing["mail_blocks_in"] = len(shown_in)
        # A doc comment came from Google's no-reply address: nothing to answer by email.
        # Nor is a reply to Junk mail prepared without the person opening it.
        reply_ref = None if reason == "doc_comment" or junk else reply_ref_for_row(last_in)
        items.append(dict(id=item_id, source="mail", account=bucket,
                          raw_account=account, who=who, title=subject, text=text, lines=quotes,
                          # The folder a rule or filter moved it to, when it is not in the Inbox.
                          folder=str(last_in.get("folder") or ""),
                          **({"junk": True} if junk else {}),
                          received_ts=float(last_in["ts"]), replied=replied, ref=ref, reply_ref=reply_ref,
                          # A sender name made to look like someone else's address (odd_sender).
                          odd_sender=odd,
                          # The newest incoming message was fetched by Harbor's own Google sign-in
                          # for a linked account (not a Mail.app copy): its sender and Message-ID
                          # are gmail_source's own reading, and only such mail can carry proof.
                          google_fetched=bool(fetched_by_gmail(last_in, linked or set())),
                          # A thread's subject is as old as the first message that carried it
                          # without a Re:/Fwd: prefix; None when no such message is in view
                          # (the original is older than the mail window, or was never seen).
                          subject_ts=_subject_ts(messages),
                          # When the newest incoming block's own words arrived, and the
                          # hashed 3-grams of earlier in-view messages (_body_timing).
                          **timing,
                          unread=last_in.get("unread"),
                          person=bool(people) or reason == "doc_comment", secret=secret,
                          # The newest incoming message's To header ("" when the cache has none).
                          to_header=str(last_in.get("to") or "")[:2000],
                          user_wrote=user_wrote,
                          **({"recall": reason} if reason else {}),
                          # The one sign of mass mail the newest person's message carries (a
                          # role mailbox, a brand's domain, a blind copy): kept, ranked lower.
                          **({"bulk_signs": shown_signs} if shown_signs else {}),
                          hash=_digest(text, replied)))
        made = items[-1]
        if made["person"] and reason != "doc_comment":
            # Read as a person, but a no-reply, promotional or automated sender
            # (guard.no_reply_expected): shown, never answered, never a person.
            from service.proactive.guard import no_reply_expected, only_reply_blocked
            probe = {**made, "sender_address": _address(last_in),
                     "text": made["text"] + "\n" + own_words(str(last_in.get("body") or ""))[0]}
            # Only an unsubscribe option or a company's own address: the reply is blocked by
            # bulk_signs, and it is still read as a person's mail, because a later step drops
            # an automated item that names no deadline (triage.validate).
            if no_reply_expected(probe) and not only_reply_blocked(probe):
                made.update(person=False, automated=True)
    # The cap is per account: a busy linked inbox never pushes out the owner's mail.
    # Open threads are kept before answered ones, so twenty answered threads never
    # push out the one still waiting; what is kept is listed newest first. What the
    # cap leaves out is counted, so the Brief can say how many more there were.
    kept, per = [], {}
    for item in sorted(items, key=_cap_rank):
        per[item["account"]] = per.get(item["account"], 0) + 1
        if per[item["account"]] <= MAX_MAIL_THREADS:
            kept.append(item)
        elif counts is not None:
            note_cut(counts, item["account"], "mail")
    kept.sort(key=lambda i: i["received_ts"], reverse=True)
    return kept


def _cap_rank(item: dict) -> tuple:
    """Which items a cap keeps first: unanswered; among those a person's own
    one-to-one mail or text and a critical alert, then a group chat or mail with
    one sign of mass mail, then an organization's notice; then unread; then newest.
    A cap falls on what was answered and on bulk or FYI items first."""
    from service.proactive.guard import REPLY_ONLY_SIGNS
    bulk = set(item.get("bulk_signs") or ()) - REPLY_ONLY_SIGNS
    if item.get("critical") or (item.get("person", True) and not item.get("group") and not bulk):
        tier = 0
    elif item.get("person", True):
        tier = 1
    else:
        tier = 2
    return (bool(item.get("replied")), tier, item.get("unread") is not True, -float(item.get("received_ts") or 0))


# --- what was left out --------------------------------------------------------------

MAX_FILTERED_ROWS = 50     # per account, newest first: what "skipped N" can open


def _stats_row(counts: dict, account: str) -> dict:
    return counts.setdefault(account, {"mail": 0, "texts": 0, "notes": 0, "filtered": 0})


def note_filtered(counts: dict, account: str, entry: dict | None) -> None:
    """Keep one dropped row ({id, source, sender, title, ts}) under the account's
    "filtered_rows", the newest MAX_FILTERED_ROWS only. The count stays "filtered"."""
    if entry is None:
        return
    kept = _stats_row(counts, account).setdefault("filtered_rows", [])
    kept.append(entry)
    kept.sort(key=lambda e: -float(e.get("ts") or 0))
    del kept[MAX_FILTERED_ROWS:]


def note_cut(counts: dict, account: str, source: str, n: int = 1) -> None:
    """Count items a cap left out, under the account's "cut" by source
    ("mail", "texts", "reminders", "notes")."""
    if n > 0:
        cut = _stats_row(counts, account).setdefault("cut", {})
        cut[source] = cut.get(source, 0) + n


def _filtered_mail_entry(row: dict, account: str) -> dict | None:
    """A dropped mail row as the Brief may list it: its sender and the subject as
    shown. None for a row that carries a secret (it is never listed)."""
    from service.proactive.triage import raw_secret
    from service.tools.imessage_tools import redact_summary_codes
    if raw_secret(f"{row.get('subject') or ''}\n{row.get('body') or ''}"):
        return None
    who = shown_sender(row)
    title = shown_title(redact_summary_codes(clean(row.get("subject"), 200)), who) or NO_SUBJECT
    ident = _message_key(row) or f"{_address(row)}|{bare_subject(clean(row.get('subject'), 200)).casefold()}|{row['ts']}"
    return {"id": "mail:" + _digest(account, "filtered", ident), "source": "mail", "sender": who,
            "title": title, "ts": float(row["ts"])}


# --- texts ----------------------------------------------------------------------


def text_records() -> list[tuple]:
    """(ts, conversation, "Sender: text", chat guid, unread, service, sender handle)
    for every cached message, oldest first. The chat guid, the delivery service
    ("iMessage", "SMS", "RCS") and the sender's own handle (the number or address
    an incoming message came from; "" for the user's own) come from the native
    record with the same timestamp (the V3 feed). Two native records at one
    timestamp that disagree give "" for all three: nothing is guessed. unread is
    None when the cache has no read state.

    The join is by timestamp only because the two rows share no other key: a
    plain V2 row names its conversation by SQLite row id ("chat:12",
    "handle:3", "message:9"), while a V3 record carries the chat GUID and the
    message GUID and no row id. A proper join needs the reader to put one shared
    key on both (the V2 conversationId, or the message GUID, on the V3 record)."""
    from service.tools import imessage_tools as im
    if im.messages_sync_state() != "ready":
        return []
    native: dict[float, set[tuple[str, str, str]]] = {}
    try:
        for record in im.structured_messages_snapshot().get("records") or []:
            stamp = record.get("timestamp")
            if isinstance(stamp, str):
                stamp = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
            if _finite(stamp) and isinstance(record.get("conversation"), str):
                service = record.get("service") if isinstance(record.get("service"), str) else ""
                sender = record.get("sender") if record.get("direction") == "incoming" \
                    and isinstance(record.get("sender"), str) else ""
                native.setdefault(round(float(stamp), 3), set()).add((record["conversation"], service, sender))
    except Exception:  # noqa: BLE001 — no native ids: no text replies, everything else stands
        native = {}
    out = []
    for ts, _identity, context, text, unread in im._parse_records():
        found = native.get(round(float(ts), 3)) or set()
        guid, service, sender = next(iter(found)) if len(found) == 1 else ("", "", "")
        out.append((float(ts), context, text, guid, unread, service, sender))
    return sorted(out, key=lambda r: r[0])


def chat_handle(guids: set[str]) -> str:
    """The other participant's handle when every message is from one one-to-one
    chat ("iMessage;-;+15551234567"); "" for a group ("…;+;chat123…"), a mix of
    chats, or an unknown chat."""
    if len(guids) != 1:
        return ""
    guid = next(iter(guids))
    service, sep, handle = guid.partition(";-;")
    if not sep or not handle or handle.casefold().startswith("chat"):
        return ""
    return handle.strip()


_SERVICES = ("iMessage", "SMS", "RCS")


ORIGIN_LINES = 3      # the newest lines a decider reads, and so the lines whose origin must be known


def text_origin(item: dict, count: int = ORIGIN_LINES) -> tuple[str, str]:
    """(handle, service) of the last `count` quoted lines of a text item, the
    lines a decider reads, only when EVERY one of them joined to the same
    one-to-one chat and the same known delivery service; else ("", "").

    Deciders (automatic adds, anything that trusts who sent a line) use this,
    never item["handle"] or item["service"]: those summarize the whole window
    for display and reply cards, and an older line must neither spoil nor
    vouch for the newest ones."""
    lines = list(item.get("lines") or [])
    chats = list(item.get("line_chat") or [])
    services = list(item.get("line_service") or [])
    if item.get("group") or count <= 0 or not lines or not (len(lines) == len(chats) == len(services)):
        return "", ""
    chats, services = chats[-count:], services[-count:]
    if any(not isinstance(c, str) or not c for c in chats) or len(set(chats)) != 1:
        return "", ""
    if any(s not in _SERVICES for s in services) or len(set(services)) != 1:
        return "", ""
    handle = chat_handle({chats[0]})
    return (handle, services[0]) if handle else ("", "")


def line_origin(item: dict, line_ts, count: int = ORIGIN_LINES) -> tuple[str, str, str]:
    """(chat guid, service, sender handle) of the ONE quoted line that arrived at
    `line_ts`, among the last `count` lines; ("", "", "") when that time is not
    known, no line has it, the lists do not line up, or two lines with that time
    disagree. For a group chat, where each line has its own sender."""
    lines = list(item.get("lines") or [])
    stamps = list(item.get("line_ts") or [])
    chats = list(item.get("line_chat") or [])
    services = list(item.get("line_service") or [])
    senders = list(item.get("line_sender") or [])
    if type(line_ts) not in (int, float) or count <= 0 or not lines \
            or not (len(lines) == len(stamps) == len(chats) == len(services) == len(senders)):
        return "", "", ""
    found = {(chats[i], services[i], senders[i]) for i in range(max(0, len(lines) - count), len(lines))
             if stamps[i] == line_ts}
    if len(found) != 1:
        return "", "", ""
    chat, service, sender = next(iter(found))
    if not all(isinstance(v, str) and v for v in (chat, service, sender)) or service not in _SERVICES:
        return "", "", ""
    return chat, service, sender.strip()


_LITERAL_LABEL = re.compile(r"^[+\d(][\d() .+-]{2,}$|^\S+@\S+$")


def _render(rows: list[tuple[float, str, str]]) -> list[str]:
    try:
        from service.tools.imessage_tools import render_for_summary
        return render_for_summary(rows)
    except Exception:  # noqa: BLE001 — the plain cached shape still names the sender first
        return [f"[{text.partition(':')[0].strip()}] {text.partition(':')[2].strip()}" for _, _, text in rows]


def tally(counts: dict, account: str, **add) -> None:
    """Add to what Harbor looked at for one account: {mail, texts, notes, filtered}."""
    row = counts.setdefault(account, {"mail": 0, "texts": 0, "notes": 0, "filtered": 0})
    for key, value in add.items():
        row[key] += value


# A service's or a campaign's own wording (opt-out lines, a code notice).
_AUTOMATED = re.compile(r"\breply\s+stop\b|\btext\s+stop\b|\bopt[ -]?out\b|\bunsubscribe\b|"
                        r"\bverification code\b|\bmsg\s*&\s*data\b", re.I)
# Not a person's wording either way, but no reason to drop: a link, a long message.
_LINK_OR_BLAST = re.compile(r"https?://|www\.", re.I)
# Automated texts that need the person, in the classes important_message_reason
# does not name: a YES/NO confirmation, a sign-in to verify, an appointment, a
# prescription, a delivery that needs them, a school closure, a travel change.
_TEXT_NOTICE = re.compile(
    r"\breply\s+(?:yes|y)\b[^.!?\n]{0,40}\b(?:no|n)\b|"
    r"\bdid you (?:use|make|authori[sz]e|attempt)\b|\bwas this you\b|\bnew (?:sign|log)[- ]?in\b|"
    r"\bunrecogni[sz]ed (?:device|sign[- ]?in|log[- ]?in)\b|"
    r"\b(?:suspicious|unusual|fraudulent)\b[^.!?\n]{0,40}\b(?:activity|charges?|transactions?|purchases?)\b|"
    r"\bappointment\b|\bprescriptions?\b|\brefill\b|"
    r"\b(?:delivery|package|parcel|shipment)\b[^.!?\n]{0,60}\b(?:failed|missed|attempted|held|on hold|"
    r"signature (?:is )?required|action (?:is )?required|could not be delivered|undeliverable)\b|"
    r"\b(?:school|schools|classes|campus|district)\b[^.!?\n]{0,60}\b(?:closed|closing|closure|cancel(?:l?ed)|"
    r"early (?:release|dismissal)|delayed opening|lockdown)\b|"
    r"\b(?:emergency alert|evacuat\w*|boil water|shelter in place|lockdown)\b|"
    r"\b(?:flight|train|trip|reservation|booking|gate)\b[^.!?\n]{0,60}\b(?:cancel(?:l?ed)|delayed|changed|"
    r"rescheduled|schedule change)\b", re.I)


def text_importance(text: str) -> str | None:
    """Why one incoming text ("Sender: words") needs the person even from an
    automated sender: important_message_reason's classes (a request, a security
    notice, a logistics change, a deadline…), or _TEXT_NOTICE's ("notice").
    None for a one-time code and for a promotion, whatever else it says."""
    from service.tools import imessage_tools as im
    body = text.partition(":")[2] if ":" in text else text
    if im._MARKETING_MESSAGE.search(body) or im._SHORT_CODE_MARKETING_MESSAGE.search(body) \
            or im._OBVIOUS_SCAM_MESSAGE.search(body):
        return None
    if im._OTP_MESSAGE.search(body) and not im._SECURITY_INCIDENT.search(body):
        return None                       # a one-time code ("expires in 10 minutes" is no deadline)
    try:
        reason = im.important_message_reason(text)
    except Exception:  # noqa: BLE001 — the detector failing keeps the narrower rule below
        reason = None
    if reason in ("authentication_notice", "uncertain_private_request"):
        reason = None
    if reason in CRITICAL_TEXT_REASONS:
        return reason
    return "notice" if _TEXT_NOTICE.search(body) else reason


# The classes that make an automated sender's text worth seeing (text_importance):
# not a deadline or a request in a campaign's words ("Priority deadline Nov 3. Apply:").
CRITICAL_TEXT_REASONS = frozenset({"security_notice", "health_or_safety", "logistics_change", "notice"})


def unknown_sender_kind(bare: str, rows: list[tuple[float, str, str]]) -> tuple[str, str | None]:
    """(kind, importance) for a conversation whose sender is only a number, a
    short code or an address, with no contact name, that the user never texted.

    kind "person": kept as a person (an Apple ID address, or a new number writing
    like a person); "service": kept, marked not a person (a short code or opt-out
    wording with something in CRITICAL_TEXT_REASONS, a link or a long message
    from a new number); "drop": a short code or opt-out wording with nothing
    critical, or texts that are all one-time codes or promotions. A link or the
    length of a message never drops it."""
    from service.tools.imessage_tools import is_summary_noise_message
    incoming = [r[2] for r in rows if r[2].partition(":")[0].strip() != "Me"]
    reasons = [text_importance(t) for t in incoming]
    important = next((r for r in reversed(reasons) if r), None)
    critical = next((r for r in reversed(reasons) if r in CRITICAL_TEXT_REASONS), None)
    bodies = [t.partition(":")[2] for t in incoming]
    if re.fullmatch(r"\d{3,8}", bare) or any(_AUTOMATED.search(b) for b in bodies):
        return ("service", critical) if critical else ("drop", None)
    if not critical and incoming and all(is_summary_noise_message(t) for t in incoming):
        return "drop", None
    if "@" in bare:
        return "person", important
    if any(_LINK_OR_BLAST.search(b) or len(b) > 280 for b in bodies):
        return "service", critical
    return "person", important


def _pretty_number(label: str) -> str:
    digits = re.sub(r"\D", "", label)
    if label.strip().startswith("+1") and len(digits) == 11:
        return f"({digits[1:4]}) {digits[4:7]}-{digits[7:]}"
    return label


def _raw_secret(text: str) -> bool:
    """A real credential in the raw lines, or a source that arrived already
    withheld (its own placeholder, not one Harbor added while summarizing)."""
    from service.proactive.triage import _WITHHELD, raw_secret
    return raw_secret(text) or bool(_WITHHELD.search(text))


def text_items(records: list[tuple], *, now: float, own: str | None = None,
               counts: dict | None = None, acknowledged: dict[str, float] | None = None,
               on_device: bool | None = None, window: float = TEXT_WINDOW_S) -> list[dict]:
    """One item per conversation active in the last few days: its latest lines,
    rendered sender-first so the model can't credit the user's words to the
    other person. `acknowledged` (chat GUID -> the time up to which the user
    acknowledged messages there with a like, love or emphasis tapback: the
    reacted-to message's time plus a millisecond, imessage_tools.acknowledged_chats
    by default) counts the last incoming line as answered when that time reaches it.
    `window` is how far back to read (lookback: wider after a long gap).

    The newest MAX_TEXT_LINES lines are read, plus the newest incoming line since
    the user last wrote that asks something, however far back in the window. A
    sender that is only a number, a short code or an address is judged by
    unknown_sender_kind."""
    from service.tools.imessage_tools import redact_secret_values, redact_summary_codes
    # Off this Mac (reading_on_device), the model reads the strict lines too.
    on_device = reading_on_device() if on_device is None else on_device
    lighter = redact_secret_values if on_device else redact_summary_codes
    own = own_account() if own is None else own
    conversations: dict[str, list[tuple[float, str, str]]] = {}
    # The same lines for the on-device model: only secret values masked.
    reading: dict[str, list[tuple[float, str, str]]] = {}
    chats: dict[str, set[str]] = {}
    services: dict[str, set[str]] = {}       # every in-window line's delivery service ("" = not known)
    origins: dict[str, list[tuple[str, str, str]]] = {}  # (chat guid, service, sender handle) per in-window row
    ever_sent: set[str] = set()
    raw_texts: dict[str, list[tuple[float, str, str]]] = {}
    unread_at: dict[tuple[str, float], bool | None] = {}
    for record in records:
        ts, context, text = record[:3]
        guid = record[3] if len(record) > 3 else ""
        unread_at[(context, ts)] = record[4] if len(record) > 4 else None
        if text.partition(":")[0].strip() == "Me":
            ever_sent.add(context)
        if now - window <= ts <= now + 300:
            conversations.setdefault(context, []).append((ts, context, redact_summary_codes(text)))
            reading.setdefault(context, []).append((ts, context, lighter(text)))
            raw_texts.setdefault(context, []).append((ts, context, text))
            if guid:
                chats.setdefault(context, set()).add(guid)
            service = str(record[5]) if len(record) > 5 and record[5] else ""
            services.setdefault(context, set()).add(service)
            sender = str(record[6]) if len(record) > 6 and isinstance(record[6], str) else ""
            origins.setdefault(context, []).append((guid if isinstance(guid, str) else "",
                                                    service if service in _SERVICES else "", sender))
    items = []
    for context, rows in conversations.items():
        # A sender who is only a number, a short code or an address that the user
        # never texted may be a campaign or a service ("Vote YES on Measure I"), or a
        # bank asking about a charge, or a relative on a new number: unknown_sender_kind.
        bare = context[len("Group "):].strip().strip('"') if context.startswith("Group ") else context
        bare = re.sub(r"\s*\(conversation \d+\)\s*$", "", bare).strip()
        if counts is not None:
            tally(counts, own, texts=1)
        raw_rows = raw_texts.get(context, rows)
        kind, importance = "person", None
        if (_LITERAL_LABEL.match(bare) or re.fullmatch(r"\d{3,8}", bare)) and context not in ever_sent:
            kind, importance = unknown_sender_kind(bare, raw_rows)
        elif re.fullmatch(r"\d{3,8}", bare):
            # A short code the user texted ("STOP", "Y" to confirm) is still a
            # service: kept, never a person to answer.
            kind = "service"
        if kind == "drop":
            if counts is not None:
                tally(counts, own, filtered=1)
                note_filtered(counts, own, _filtered_text_entry(context, raw_rows))
            continue
        keep = _kept_lines(raw_rows)
        row_origins = [o for i, o in enumerate(origins.get(context, [])) if i in keep]
        read_rows = [r for i, r in enumerate(reading.get(context, rows)) if i in keep]
        raw_rows = [r for i, r in enumerate(raw_rows) if i in keep]
        rows = [r for i, r in enumerate(rows) if i in keep]
        incoming = [(r, o) for r, o in zip(rows, row_origins) if r[2].partition(":")[0].strip() != "Me"]
        incoming_origins = [o for _, o in incoming]
        incoming = [r for r, _ in incoming]
        if not incoming:
            continue
        group = context.startswith("Group ")
        label = clean(context[len("Group "):].strip().strip('"') if group else _pretty_number(context), 60)
        replied = rows[-1][2].partition(":")[0].strip() == "Me"
        if not replied:
            if acknowledged is None:
                from service.tools.imessage_tools import acknowledged_chats
                acknowledged = acknowledged_chats()
            # The user acknowledged messages up to `reacted` with a tapback (the
            # reacted-to message's time plus a millisecond): reaching the last
            # incoming line answers it; a reaction to an older line does not.
            reacted = max((acknowledged.get(g, float("-inf")) for g in chats.get(context, set()) if isinstance(g, str)),
                          default=float("-inf"))
            replied = reacted >= incoming[-1][0]
        rendered = _render(read_rows)
        # The newest lines are kept; the oldest go first.
        text, _first = fit_newest("Conversation: " + label + (" (group)" if group else "") + "\n", rendered,
                                  MAX_ITEM_CHARS)
        # line_ts: when each quoted line itself arrived, one per entry of `lines`. An item's
        # received_ts is only its NEWEST line; a rule about when something arrived (acting.allows)
        # must use the time of the line it is reading, never the conversation's latest.
        # line_chat / line_service: the chat GUID and delivery service of each quoted line
        # ("" = not known), also one per entry of `lines`. Deciders read these through
        # text_origin(), never the whole-conversation `handle` / `service` below.
        # line_sender: the handle each quoted line itself came from ("" = not known). In a group
        # chat this is the only thing that says WHO wrote a line: the name in front of it is a label.
        quotes, line_ts, line_chat, line_service, line_sender = [], [], [], [], []
        for (stamp, _, line), (chat, service, sender_handle) in zip(incoming, incoming_origins):
            sender, _, body = line.partition(":")
            if body.strip():
                quotes.append(clean(body, 300))
                line_ts.append(float(stamp))
                line_chat.append(chat)
                line_service.append(service)
                line_sender.append(sender_handle)
        # The incoming lines since the user's own last line: what a reply card is
        # about. An earlier ask the user already answered must not headline it.
        # Empty when the user hasn't written in this window: then every line is
        # still waiting, and nothing was "after your last reply".
        last_mine = max((i for i, r in enumerate(rows) if r[2].partition(":")[0].strip() == "Me"), default=-1)
        pending = [clean(line.partition(":")[2], 300) for _, _, line in rows[last_mine + 1:]
                   if line.partition(":")[0].strip() != "Me" and line.partition(":")[2].strip()] \
            if last_mine >= 0 else []
        last_in = incoming[-1]
        speaker = last_in[2].partition(":")[0].strip()
        who = label if not group else (f"{speaker} in {label}" if speaker else label)
        items.append(dict(id="messages:" + _digest(context), source="messages", account=own, raw_account="",
                          who=who, title=label, text=text, lines=quotes, line_ts=line_ts,
                          line_chat=line_chat, line_service=line_service, line_sender=line_sender, pending=pending,
                          received_ts=last_in[0],
                          replied=replied, group=group, person=kind == "person",
                          # An automated sender's text kept for what it needs (unknown_sender_kind).
                          **({"automated": True} if kind == "service" else {}),
                          **({"important": importance} if importance else {}),
                          unread=unread_at.get((context, last_in[0])),
                          user_wrote=any(r[2].partition(":")[0].strip() == "Me" for r in rows),
                          # Whom a reply goes to: the one one-to-one chat among the lines that
                          # joined to a chat ("" for a group or a mix). For reply cards and display
                          # only; a decider that trusts the sender uses text_origin(item).
                          handle="" if group else chat_handle(chats.get(context, set())),
                          # How the conversation's lines were delivered: one service when every line
                          # in view says the same, else "". Display/compatibility summary only:
                          # deciders use text_origin(item), which reads the per-line lists (only an
                          # iMessage's sender is one Apple verified; an SMS sender can be forged).
                          service=next(iter(services.get(context) or {""})) if len(services.get(context) or ()) == 1 else "",
                          # Read from the raw lines before redaction: Harbor's own
                          # "(private details omitted)" alone never withholds a chat.
                          secret=_raw_secret("\n".join(r[2] for r in raw_rows)),
                          ref={"kind": "text", "conversation": context, "label": label},
                          reply_ref="messages:" + context, hash=_digest(text, replied)))
    # Unanswered conversations are kept before answered ones (an unanswered
    # three-day-old ask outranks twenty chats the user already replied to).
    # A person's one-to-one conversation outranks a group and an automated sender's
    # (_cap_rank); what the cap leaves out is counted.
    ranked = sorted(items, key=_cap_rank)
    kept = ranked[:MAX_CONVERSATIONS]
    if counts is not None:
        note_cut(counts, own, "texts", len(ranked) - len(kept))
    kept.sort(key=lambda i: i["received_ts"], reverse=True)
    return kept


def _asks(text: str) -> bool:
    """An incoming line ("Sender: words") that asks something of the user."""
    body = text.partition(":")[2]
    if "?" in body:
        return True
    try:
        from service.tools.imessage_tools import important_message_reason
        return important_message_reason(text) is not None
    except Exception:  # noqa: BLE001
        return False


def _kept_lines(rows: list[tuple[float, str, str]]) -> set[int]:
    """Indexes of the lines a text item reads: the newest MAX_TEXT_LINES, and
    the newest incoming line since the user's own last one that asks something,
    when it is older than those (an ask nine lines back, then chatter)."""
    keep = set(range(max(0, len(rows) - MAX_TEXT_LINES), len(rows)))
    first = min(keep, default=0)
    last_mine = max((i for i, r in enumerate(rows) if r[2].partition(":")[0].strip() == "Me"), default=-1)
    for i in range(first - 1, last_mine, -1):
        if rows[i][2].partition(":")[0].strip() != "Me" and _asks(rows[i][2]):
            keep.add(i)
            break
    return keep


def _filtered_text_entry(context: str, rows: list[tuple[float, str, str]]) -> dict | None:
    """A dropped conversation as the Brief may list it: who, the newest incoming
    text's first 80 characters, when. None when its lines carry a secret."""
    from service.tools.imessage_tools import redact_summary_codes
    incoming = [r for r in rows if r[2].partition(":")[0].strip() != "Me"]
    if not incoming or _raw_secret("\n".join(r[2] for r in rows)):
        return None
    ts, _, text = incoming[-1]
    title = clean(redact_summary_codes(text.partition(":")[2]), 200)[:80]
    return {"id": "messages:" + _digest(context), "source": "texts", "sender": clean(_pretty_number(context), 60),
            "title": title, "ts": float(ts)}


# --- notes ------------------------------------------------------------------------


_TODO_LINE = re.compile(r"^\s*(?:[-*]\s+\[ \]\s+|TODO:?\s+|Action(?: item)?:\s+)(.+)", re.I)


MAX_NOTE_TODOS = 60


# --- picked WhatsApp, Slack and Discord chats (auto-add only) ----------------------


def chat_item_id(platform: str, channel_id: str) -> str:
    """The item id of one picked chat: what auto-add's records hold instead of the chat's
    own id, and what unpicking it scrubs them by (ProactiveStore.forget_chat_quotes)."""
    return "chats:" + _digest(platform, channel_id)


def picked_chat_ids() -> set[str] | None:
    """The item ids of every chat picked now, in every app; None if the selection can't be read."""
    try:
        from service.platforms import selection
        from service.platforms.base import PLATFORM_IDS
        return {chat_item_id(pid, c) for pid in PLATFORM_IDS for c in selection.selected(pid)}
    except Exception:  # noqa: BLE001
        return None


def chat_items(now: float | None = None, *, own: str | None = None,
               window: float = TEXT_WINDOW_S) -> list[dict]:
    """One item per picked chat with a line written to the owner in the window, for
    auto-add only (cycle._chat_candidates; never collect(), triage, a card or a reply).

    IMPORTANT rules:
    - Only chats the owner picked in Settings › Apps, and only while that app is
      connected and was read in this launch (chat_attention.platforms). The store holds
      nothing else; the selection is checked again here.
    - Only lines written to the owner (chat_attention.addressed): a Slack or WhatsApp
      DM's incoming lines; in a Slack group or channel, a line whose mention markup names
      the owner's account id (not a reply in their thread that doesn't). Never a Discord channel or a
      WhatsApp group, never a bot. Other people's chatter is never read. The owner's own lines are kept,
      so a plain "yes" after a date still counts as handled (autoadd._confirmed).
    - Who wrote a line is the platform's own sender field (line_who), never a name in the text.
    - Which yes a line needs follows its own `platform` (autoadd._action_of): Slack "add_chats",
      WhatsApp "add_chats_whatsapp".
    - Lines are redacted the way a text's are (redact_summary_codes); `secret` comes
      from the raw lines, so a chat that carried a code is never acted on."""
    now = time.time() if now is None else now
    try:
        from service.assistant import chat_attention
        chosen = chat_attention.platforms()
    except Exception:  # noqa: BLE001 — a broken chat app never takes a cycle with it
        return []
    if not chosen:
        return []
    from service.platforms import registry, selection, store
    own = own_account() if own is None else own
    items = []
    for pid in chosen:
        adapter = registry.get(pid)
        app = adapter.label if adapter is not None else pid
        picked = selection.selected(pid)
        held = [m for m in store.messages(pid) if m.channel_id in picked]
        to_owner = chat_attention.addressed(held)
        by_chat: dict[str, list] = {}
        for m in held:
            if now - window <= m.timestamp <= now + 300:
                by_chat.setdefault(m.channel_id, []).append(m)
        for channel_id, rows in by_chat.items():
            item = _chat_item(pid, app, channel_id, sorted(rows, key=lambda m: m.timestamp), to_owner, own)
            if item is not None:
                items.append(item)
    items.sort(key=lambda i: i["received_ts"], reverse=True)
    return items[:MAX_CONVERSATIONS]


def _chat_item(pid: str, app: str, channel_id: str, messages: list, to_owner: set[str], own: str) -> dict | None:
    from service.assistant.chat_attention import _sender, safe_url
    from service.tools.imessage_tools import redact_summary_codes
    kept = [m for m in messages if m.direction == "out" or m.message_id in to_owner][-MAX_TEXT_LINES:]
    incoming = [m for m in kept if m.direction == "in"]
    if not incoming:
        return None
    newest = kept[-1]
    group = newest.channel_kind != "dm"
    chat = clean(" ".join(str(newest.channel_label or "").split()), 60) or app
    label = f"{app} · {chat}"

    def line(m) -> str:
        who = "Me" if m.direction == "out" else (_sender(m) or "Someone")
        return f"{who}: {' '.join(str(m.text or '').split())}"

    raw = [(float(m.timestamp), label, line(m)) for m in kept]
    rows = [(ts, ctx, redact_summary_codes(text)) for ts, ctx, text in raw]
    text, _first = fit_newest("Conversation: " + label + (" (group)" if group else "") + "\n", _render(rows),
                              MAX_ITEM_CHARS)
    quotes, line_ts, line_who = [], [], []
    for m, (_ts, _ctx, redacted) in zip(kept, rows):
        body = redacted.partition(":")[2]
        if m.direction == "in" and body.strip():
            quotes.append(clean(body, 300))
            line_ts.append(float(m.timestamp))
            line_who.append(clean(_sender(m), 60))
    if not quotes:
        return None
    last_mine = max((i for i, m in enumerate(kept) if m.direction == "out"), default=-1)
    pending = [clean(r[2].partition(":")[2], 300) for m, r in zip(kept[last_mine + 1:], rows[last_mine + 1:])
               if m.direction == "in" and r[2].partition(":")[2].strip()] if last_mine >= 0 else []
    last_in = incoming[-1]
    speaker = line_who[-1]
    who = (speaker or chat) if not group else (f"{speaker} in {chat}" if speaker else chat)
    return dict(id=chat_item_id(pid, channel_id), source="chats", account=own, raw_account="",
                app=app, platform=pid, who=who, title=chat, text=text, lines=quotes, line_ts=line_ts,
                line_who=line_who, pending=pending, received_ts=float(last_in.timestamp),
                replied=newest.direction == "out", group=group, person=True, unread=last_in.unread,
                user_wrote=last_mine >= 0, secret=_raw_secret("\n".join(r[2] for r in raw)),
                url=safe_url(last_in.url),
                ref={"kind": "chat", "platform": pid, "channel_id": channel_id, "label": chat},
                hash=_digest(text, newest.direction == "out"))


def note_items(*, own: str | None = None, counts: dict | None = None) -> list[dict]:
    """Explicit unchecked tasks in Notes ("- [ ] …", "TODO: …"): to-dos as written,
    the first MAX_NOTE_TODOS; the rest are counted under `counts`' "cut"."""
    from service.tools.imessage_tools import redact_summary_codes
    from service.tools.notes_tools import raw_notes_snapshot
    own = own_account() if own is None else own
    snapshot = raw_notes_snapshot()
    if getattr(snapshot, "origin", "") != "live":
        return []
    items = []
    for row in snapshot.records:
        same: dict[str, int] = {}          # a to-do's words -> how many earlier lines had them
        lines = str(row.get("body") or "").splitlines()
        quotes = [clean(redact_summary_codes(m.group(1)), 200) if (m := _TODO_LINE.match(line)) else None
                  for line in lines]
        # How many to-do lines in this note carry each set of words (legacy_id below).
        total: dict[str, int] = {}
        for quote in quotes:
            if quote:
                total[quote.casefold()] = total.get(quote.casefold(), 0) + 1
        for index, quote in enumerate(quotes):
            if quote is None:
                continue
            if not quote or re.search(r"details omitted", quote, re.I):
                continue
            from service.proactive.guard import source_sensitive
            if source_sensitive(quote):
                continue
            if len(items) >= MAX_NOTE_TODOS:
                if counts is None:
                    return items
                note_cut(counts, own, "notes")
                continue
            # Keyed by the words, not the line number: a line added or deleted above must
            # not hand this to-do's id, and its done mark, to the line that takes its place.
            words = quote.casefold()
            same[words] = same.get(words, 0) + 1
            ident = f"{row.get('reference')}:{words}:{same[words]}"
            item = dict(id="notes:" + _digest(ident), source="notes", account=own, raw_account="",
                        who=clean(row.get("title"), 80), title=quote, text=quote, lines=[quote],
                        received_ts=None, replied=False, ref={"kind": "note", "reference": row.get("reference")},
                        reply_ref=None, hash=_digest(quote))
            if total.get(words) == 1:
                # The id an earlier Harbor gave this line (its line number), so a done mark or
                # dismissal kept under it still finds this to-do once (store.adopt_note_marks).
                # Only for words this note has once: a repeated to-do can't say which line it was.
                item["legacy_id"] = "notes:" + _digest(f"{row.get('reference')}:{index}")
            items.append(item)
    return items


# --- calendar and reminders ------------------------------------------------------


def _midnight(now: float, tz: str) -> float:
    zone = ZoneInfo(tz)
    local = datetime.fromtimestamp(now, zone)
    return datetime.combine(local.date(), datetime.min.time(), zone).timestamp()


def _midnight_after(start: float, tz: str, days: int) -> float:
    """The local midnight `days` calendar days from the one at `start`: a day
    that changes the clock is 23 or 25 hours long, never a fixed 86400 s."""
    zone = ZoneInfo(tz)
    day = datetime.fromtimestamp(start, zone).date() + timedelta(days=days)
    return datetime.combine(day, datetime.min.time(), zone).timestamp()


MAX_UNDATED_REMINDERS = 20


def schedule(store, now: float, tz: str, *, own: str | None = None, linked: set[str] | None = None,
             counts: dict | None = None) -> dict:
    """{"calendar": today's and tomorrow's events, "past_calendar": linked Google accounts' last week, "reminders": open reminders
    (overdue, due by tomorrow, and undated)}, each row {id, title, when_ts,
    all_day, account, source}. `counts` gets how many undated reminders the cap left out."""
    own = own_account() if own is None else own
    linked = gmail_accounts() if linked is None else linked
    start = _midnight(now, tz)
    end = _midnight_after(start, tz, 2)
    past_start = _midnight_after(start, tz, -PAST_CALENDAR_DAYS)
    try:
        rows = store.upcoming(now - 14 * 86400, days=16)
    except Exception:  # noqa: BLE001
        rows = []
    try:
        hidden = store.hidden_commitment_ids(now)
    except Exception:  # noqa: BLE001
        hidden = set()
    from service.assistant.stale_reminders import passed_date
    calendar, reminders, past = [], [], []
    linked_set = {str(a).casefold() for a in linked}
    for row in rows:
        if row.get("id") in hidden or not _finite(row.get("when_ts")):
            continue
        # A Harbor-only reminder for an event that's over (Apple ones reach here only if Kept).
        if row.get("source") == "manual" and passed_date(row.get("title"), row["when_ts"], now, tz):
            continue
        entry = dict(id=str(row["id"]), title=clean(row.get("title"), 200), when_ts=float(row["when_ts"]),
                     all_day=bool(row.get("all_day")), source=row.get("source"),
                     account=calendar_account(row, linked=linked, own=own) if row.get("source") == "calendar"
                     else own)
        end_ts = row.get("end_ts")
        if _finite(end_ts) and float(end_ts) > entry["when_ts"]:
            entry["end_ts"] = float(end_ts)
        if not entry["title"]:
            continue
        if row.get("source") == "calendar" or row.get("kind") in ("event", "meeting"):
            if start <= entry["when_ts"] < end:
                calendar.append(entry)
            elif (past_start <= entry["when_ts"] < start
                  and str(entry["account"]).casefold() in linked_set):
                # A linked Google account's last week: a meeting that just
                # happened can need a follow-up.
                past.append(entry)
        elif row.get("source") in ("reminders", "manual") and entry["when_ts"] < end:
            reminders.append(entry)
    try:
        undated = store.undated_reminders()
    except Exception:  # noqa: BLE001
        undated = []
    if counts is not None:
        note_cut(counts, own, "reminders", len(undated) - MAX_UNDATED_REMINDERS)
    for row in undated[:MAX_UNDATED_REMINDERS]:
        title = clean(row.get("title"), 200)
        if title:
            reminders.append(dict(id="undated:" + str(row.get("source_id")), title=title, when_ts=None,
                                  all_day=False, source="reminders", account=own))
    calendar.sort(key=lambda r: r["when_ts"])
    past.sort(key=lambda r: r["when_ts"], reverse=True)
    ongoing = _ongoing(store, now, start, _midnight_after(start, tz, 1), hidden, linked=linked, own=own)
    missing_end = [entry for entry in calendar if "end_ts" not in entry]
    if missing_end and hasattr(store, "calendar_events_overlapping"):
        ends_by_id: dict[str, float] = {}
        try:
            for row in store.calendar_events_overlapping(start, end):
                if _finite(row.get("end_ts")) and row.get("id") is not None:
                    ends_by_id[str(row["id"])] = float(row["end_ts"])
        except Exception:  # noqa: BLE001
            ends_by_id = {}
        for entry in missing_end:
            end_ts = ends_by_id.get(entry["id"])
            if _finite(end_ts) and float(end_ts) > entry["when_ts"]:
                entry["end_ts"] = float(end_ts)
    return {"calendar": calendar, "reminders": reminders, "past_calendar": past,
            "ongoing": ongoing}


def _ongoing(store, now: float, start: float, day_end: float, hidden: set, *, linked, own: str) -> list[dict]:
    """Today's events that already started and haven't ended (a conference that
    began yesterday, a meeting in progress), each with its end_ts. For the
    Brief's summary sentence only: never to-dos or cards."""
    try:
        rows = store.calendar_events_overlapping(start, day_end)
    except Exception:  # noqa: BLE001 — no end times: nothing is known to be on now
        return []
    out = []
    for row in rows:
        end = row.get("end_ts")
        if (row.get("id") in hidden or not _finite(row.get("when_ts")) or not _finite(end)
                or not float(row["when_ts"]) <= now < float(end)):
            continue
        title = clean(row.get("title"), 200)
        if title:
            out.append(dict(id=str(row["id"]), title=title, when_ts=float(row["when_ts"]), end_ts=float(end),
                            all_day=bool(row.get("all_day")), source="calendar",
                            account=calendar_account(row, linked=linked, own=own)))
    return out


# --- everything -------------------------------------------------------------------


def collect(now: float | None = None, tz: str = "UTC", counts: dict | None = None,
            sent: list[dict] | None = None, since: float | None = None) -> list[dict]:
    """Every mail, text and note item, each source on its own: one failing
    never takes the others with it. `counts` gets, per account, everything
    looked at, including the bulk mail and campaign texts left out ("filtered",
    and the newest of them as "filtered_rows") and what a cap left out ("cut",
    by source). `sent` is the user's own sent mail; by default the Google-linked
    accounts' plus the Apple Mail Sent rows the cycle last read (no I/O here).
    `since` is when the last completed cycle ran (last_cycle_ts() by default):
    after a longer gap than a source's window, it reads back to then (lookback)."""
    now = time.time() if now is None else now
    since = last_cycle_ts() if since is None else since
    if sent is None:
        sent = sent_rows() + cached_native_sent()
    linked, own = gmail_accounts(), own_account()
    items: list[dict] = []
    try:
        from service.memory.identity import user_emails
        mine = {e.casefold() for e in user_emails()}
    except Exception:  # noqa: BLE001
        mine = set()
    try:
        items += mail_items(mail_rows(now, linked, lookback(MAIL_WINDOW_S, now, since), counts=counts,
                                      sent=sent, mine=mine), mine=mine, now=now, tz=tz, linked=linked, own=own,
                            counts=counts, sent=sent, known_ids=known_item_ids())
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
    try:
        items += text_items(text_records(), now=now, own=own, counts=counts,
                            window=lookback(TEXT_WINDOW_S, now, since))
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()
    try:
        notes = note_items(own=own, counts=counts)
        items += notes
        if counts is not None:
            for note in notes:
                tally(counts, note.get("account") or own, notes=1)
    except Exception:  # noqa: BLE001
        pass
    return items

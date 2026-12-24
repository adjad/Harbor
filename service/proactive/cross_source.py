"""Pure pre-judge cross-source verification: calendar conflicts and dollar deltas.

Computes deterministic `[FACT]` lines before the judge model runs so small
local models never have to do time-interval overlap checks or percentage/dollar
arithmetic in their head:

1. Calendar-vs-ask time conflicts: compares clock-timed asks in surviving mail,
   texts, or notes against timed calendar events in `sched["calendar"]`.
2. Invoice-vs-quote dollar deltas: pairs related quote/estimate mentions with
   invoice/bill mentions (within one thread or across survivors sharing a
   sender/vendor or distinctive topic) and computes exact `Decimal` dollar and
   percentage deltas (e.g. `+$250.00 / +20.8%`).

Pure: no model calls, no I/O, fail-closed on missing or malformed fields.
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from zoneinfo import ZoneInfo

from service.proactive import guard

DEFAULT_EVENT_DURATION_S = 3600.0
DEFAULT_ASK_DURATION_S = 1800.0

_DOLLAR_RE = re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?!\d)")

_QUOTE_CUE = re.compile(
    r"\b(?:quot(?:e|ed|es|ation)|estimat(?:e|ed|es)|bid|proposal|proposed|"
    r"agreed(?:\s+(?:price|rate|amount|total))?|original(?:\s+(?:price|cost|amount|total))?|"
    r"budget(?:ed)?|retainer)\b",
    re.I,
)
_INVOICE_CUE = re.compile(
    r"\b(?:invoic(?:e|ed|es)|bill(?:ed|ing)?|charg(?:e|ed|es)|"
    r"amount\s+due|balance\s+due|total\s+due|final\s+(?:bill|total|amount|charge)|"
    r"statement|payment\s+due|billed|owed|receipt)\b",
    re.I,
)

_GENERIC_TOPIC_WORDS = frozenset({
    "the", "and", "for", "with", "from", "your", "our", "this", "that", "have", "has", "was", "were",
    "are", "will", "would", "could", "should", "please", "thanks", "thank", "hello", "dear", "regards",
    "quote", "quoted", "quotes", "quotation", "estimate", "estimated", "estimates", "proposal", "proposed",
    "bid", "budget", "invoice", "invoiced", "invoices", "bill", "billed", "billing", "charge", "charged",
    "charges", "total", "amount", "balance", "payment", "price", "cost", "fee", "fees", "due", "final",
    "original", "agreed", "updated", "new", "attached", "attached", "summary", "email", "mail", "message",
    "text", "note", "subject", "reply", "fwd", "today", "tomorrow", "friday", "monday", "tuesday",
    "wednesday", "thursday", "saturday", "sunday", "week", "month", "year", "paid", "pay", "sent",
    "send", "receipt", "statement", "order", "number", "usd", "dollars",
})

_PUBLIC_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "outlook.com", "hotmail.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com",
    "live.com", "msn.com", "comcast.net", "example.com", "example.org", "example.net",
})

_STOP_WORDS = frozenset(
    "the a an and or to of for in on at with about from by is are be this that it you your my me "
    "we us our i re fwd let lets can could would will please just get got have has".split()
)


def _finite(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9']+", (text or "").casefold()) if len(w) >= 3 and w not in _STOP_WORDS}


def _topic_words(text: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z]{3,}", (text or "").casefold())
        if w not in _GENERIC_TOPIC_WORDS
    }


def _fmt_clock(ts: float, tz: str) -> str:
    local = datetime.fromtimestamp(ts, ZoneInfo(tz))
    return local.strftime("%-I:%M %p")


def _fmt_day_clock(ts: float, tz: str) -> str:
    local = datetime.fromtimestamp(ts, ZoneInfo(tz))
    return local.strftime("%a %b %-d at %-I:%M %p")


def _survivor_entries(survivors: list[dict], ids: dict[str, dict] | None) -> list[tuple[str, dict]]:
    if ids:
        out = []
        for sid, entry in ids.items():
            if entry.get("kind") == "item" and isinstance(entry.get("survivor"), dict):
                out.append((sid, entry["survivor"]))
        if out:
            return out
    return [(f"S{n}", s) for n, s in enumerate(survivors or [], 1)]


def _calendar_entries(sched: dict, ids: dict[str, dict] | None) -> list[tuple[str, dict]]:
    if ids:
        out = []
        for cid, entry in ids.items():
            if cid.startswith("C") and entry.get("kind") == "calendar" and isinstance(entry.get("row"), dict):
                out.append((cid, entry["row"]))
        if out:
            return out
    return [(f"C{n}", row) for n, row in enumerate((sched or {}).get("calendar") or [], 1)]


def _extract_ask_time(survivor: dict, now: float, tz: str) -> tuple[float, str] | None:
    """Resolve the first clock-timed ask in a survivor, returning (ts, source_phrase)."""
    item = survivor.get("item") or {}
    result = survivor.get("result") or {}
    if result.get("sensitive") or result.get("withheld") or item.get("secret"):
        return None
    arrival = float(item["received_ts"]) if _finite(item.get("received_ts")) else float(now)
    candidates: list[str] = []
    for text in (result.get("asks_of_me"), result.get("summary")):
        if isinstance(text, str) and text.strip():
            candidates.append(text.strip())
    for line in reversed(item.get("lines") or []):
        if isinstance(line, str) and line.strip():
            candidates.append(line.strip())
    for text in candidates:
        due_ts, _label, has_clock = guard.resolve_due(text, arrival, tz)
        if due_ts is not None and has_clock:
            return float(due_ts), text
    return None


def _is_same_event(ask_text: str, item_title: str, event_title: str) -> bool:
    """True when the ask simply refers to the same event already on the calendar."""
    ev_words = _content_words(event_title)
    if len(ev_words) < 2:
        return False
    combined = _content_words(f"{ask_text} {item_title}")
    return ev_words <= combined


def calendar_ask_conflicts(
    survivors: list[dict],
    sched: dict,
    now: float,
    tz: str,
    *,
    ids: dict[str, dict] | None = None,
) -> list[str]:
    """Return `[FACT]` lines for every clock-timed ask overlapping a timed calendar event."""
    cal_entries = _calendar_entries(sched, ids)
    if not cal_entries:
        return []
    timed_events: list[tuple[str, dict, float, float]] = []
    for cid, ev in cal_entries:
        if ev.get("all_day") or not _finite(ev.get("when_ts")):
            continue
        start = float(ev["when_ts"])
        end_raw = ev.get("end_ts")
        end = float(end_raw) if _finite(end_raw) and float(end_raw) > start else start + DEFAULT_EVENT_DURATION_S
        timed_events.append((cid, ev, start, end))
    if not timed_events:
        return []

    facts: list[str] = []
    seen: set[tuple[str, str]] = set()
    for sid, survivor in _survivor_entries(survivors, ids):
        found = _extract_ask_time(survivor, now, tz)
        if found is None:
            continue
        ask_ts, ask_phrase = found
        ask_end = ask_ts + DEFAULT_ASK_DURATION_S
        item = survivor.get("item") or {}
        who = guard.clean(guard.sanitize_untrusted_text(item.get("who") or ""), 40)
        item_title = str(item.get("title") or "")
        for cid, ev, ev_start, ev_end in timed_events:
            if not (ask_ts < ev_end and ev_start < ask_end):
                continue
            ev_title = guard.clean(guard.sanitize_untrusted_text(ev.get("title") or ""), 80)
            if _is_same_event(ask_phrase, item_title, ev_title):
                continue
            key = (sid, cid)
            if key in seen:
                continue
            seen.add(key)
            who_part = f"{who} asks for " if who else "asks for "
            facts.append(
                f"[FACT] Schedule conflict: [{sid}] ({who_part}{_fmt_day_clock(ask_ts, tz)}) "
                f"overlaps [{cid}] \"{ev_title}\" ({_fmt_clock(ev_start, tz)}–{_fmt_clock(ev_end, tz)})."
            )
    return facts


def _parse_dollar(raw: str) -> Decimal | None:
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return None
    if value <= 0:
        return None
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _classify_amount(line: str, match_start: int, match_end: int, fallback_context: str) -> str | None:
    """Classify a single `$amount` occurrence as `'quote'`, `'invoice'`, or `None`."""
    # Look closest before the amount first (e.g. "quote was $1,200, invoice is $1,450").
    before = line[max(0, match_start - 50):match_start]
    # Trim before at the previous dollar sign if there was an earlier amount on this line.
    prev_dollar = before.rfind("$")
    if prev_dollar != -1:
        before = before[prev_dollar + 1:]
    after = line[match_end:min(len(line), match_end + 35)]
    next_dollar = after.find("$")
    if next_dollar != -1:
        after = after[:next_dollar]

    q_before = list(_QUOTE_CUE.finditer(before))
    i_before = list(_INVOICE_CUE.finditer(before))
    if q_before or i_before:
        q_pos = q_before[-1].end() if q_before else -1
        i_pos = i_before[-1].end() if i_before else -1
        if q_pos != i_pos:
            return "quote" if q_pos > i_pos else "invoice"

    q_after = bool(_QUOTE_CUE.search(after))
    i_after = bool(_INVOICE_CUE.search(after))
    if q_after and not i_after:
        return "quote"
    if i_after and not q_after:
        return "invoice"

    # Fall back to the whole item's title/subject when the line only states the amount.
    q_ctx = bool(_QUOTE_CUE.search(fallback_context))
    i_ctx = bool(_INVOICE_CUE.search(fallback_context))
    if q_ctx and not i_ctx:
        return "quote"
    if i_ctx and not q_ctx:
        return "invoice"
    return None


def _sender_domain(item: dict) -> str:
    ref = item.get("ref") if isinstance(item.get("ref"), dict) else {}
    addr = str(item.get("sender_address") or ref.get("to") or "").strip().casefold()
    _local, sep, domain = addr.rpartition("@")
    if sep and domain and domain not in _PUBLIC_DOMAINS:
        return domain
    return ""


def _extract_monetary_mentions(survivors: list[dict], ids: dict[str, dict] | None) -> list[dict]:
    mentions: list[dict] = []
    for sid, survivor in _survivor_entries(survivors, ids):
        item = survivor.get("item") or {}
        result = survivor.get("result") or {}
        if result.get("sensitive") or result.get("withheld") or item.get("secret"):
            continue
        title = str(item.get("title") or "")
        who = str(item.get("who") or "")
        summary = str(result.get("summary") or "")
        asks = str(result.get("asks_of_me") or "")
        raw_text = str(item.get("text") or "")
        fallback_context = f"{title} {summary} {asks}"
        topics = _topic_words(f"{title} {who} {summary} {asks} {raw_text[:400]}")
        who_key = re.sub(r"\s+", " ", who).strip().casefold()
        domain = _sender_domain(item)

        seen_in_item: set[tuple[str, Decimal]] = set()
        # Scan sanitized text lines plus title/summary/asks.
        scan_lines = raw_text.splitlines() or [fallback_context]
        if title and title not in raw_text:
            scan_lines = [title, *scan_lines]
        for line in scan_lines:
            if not line or "$" not in line:
                continue
            for match in _DOLLAR_RE.finditer(line):
                amt = _parse_dollar(match.group(1))
                if amt is None:
                    continue
                role = _classify_amount(line, match.start(), match.end(), fallback_context)
                if role is None:
                    continue
                if (role, amt) in seen_in_item:
                    continue
                seen_in_item.add((role, amt))
                mentions.append({
                    "sid": sid,
                    "role": role,
                    "amount": amt,
                    "who_key": who_key,
                    "domain": domain,
                    "topics": topics,
                })
    return mentions


def _related_mentions(quote: dict, invoice: dict) -> bool:
    if quote["sid"] == invoice["sid"]:
        return True
    if quote["who_key"] and quote["who_key"] == invoice["who_key"]:
        return True
    if quote["domain"] and quote["domain"] == invoice["domain"]:
        return True
    return bool(quote["topics"] & invoice["topics"])


def format_dollar_delta(quote_amount: Decimal, invoice_amount: Decimal) -> str:
    """Format exact dollar and percentage delta, e.g. `+$250.00 / +20.8%`."""
    delta = invoice_amount - quote_amount
    sign = "+" if delta >= 0 else "-"
    pct = ((delta / quote_amount) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return f"{sign}${abs(delta):,.2f} / {sign}{abs(pct):.1f}%"


def invoice_quote_deltas(
    survivors: list[dict],
    *,
    ids: dict[str, dict] | None = None,
) -> list[str]:
    """Return `[FACT]` lines for exact invoice-vs-quote dollar discrepancies."""
    mentions = _extract_monetary_mentions(survivors, ids)
    quotes = [m for m in mentions if m["role"] == "quote"]
    invoices = [m for m in mentions if m["role"] == "invoice"]
    if not quotes or not invoices:
        return []

    facts: list[str] = []
    seen: set[tuple[str, str, Decimal, Decimal]] = set()
    for inv in invoices:
        for quo in quotes:
            if not _related_mentions(quo, inv):
                continue
            if inv["amount"] == quo["amount"]:
                continue
            key = (quo["sid"], inv["sid"], quo["amount"], inv["amount"])
            if key in seen:
                continue
            seen.add(key)
            delta_str = format_dollar_delta(quo["amount"], inv["amount"])
            if quo["sid"] == inv["sid"]:
                facts.append(
                    f"[FACT] Invoice vs quote delta in [{inv['sid']}]: "
                    f"invoice ${inv['amount']:,.2f} vs quote ${quo['amount']:,.2f} ({delta_str})."
                )
            else:
                facts.append(
                    f"[FACT] Invoice vs quote delta: [{inv['sid']}] invoice ${inv['amount']:,.2f} "
                    f"vs [{quo['sid']}] quote ${quo['amount']:,.2f} ({delta_str})."
                )
    return facts


def compute_facts(
    survivors: list[dict],
    sched: dict,
    now: float,
    tz: str,
    *,
    ids: dict[str, dict] | None = None,
) -> list[str]:
    """All deterministic pre-judge `[FACT]` lines across sources."""
    return (
        calendar_ask_conflicts(survivors, sched, now, tz, ids=ids)
        + invoice_quote_deltas(survivors, ids=ids)
    )

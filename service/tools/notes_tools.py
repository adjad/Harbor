"""Notes.app search — raw, verbatim lookup (no summarization; there's nothing
to digest — a note IS the content the user wants back).

Read by the Swift app (NotesReader.swift, Notes Automation access) and pushed
to /assistant/sync/notes once/day, same reasoning as email_tools.py's raw
cache: note bodies are personal content, so this uses the same TTL-purge
lifecycle rather than sitting in memory indefinitely.
"""
from __future__ import annotations

import math
import hashlib
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from types import MappingProxyType
from typing import Mapping

from service.publication_authority import Authority, LIVE_CLOCK, Witness, mutating
from service.tools import cache_store
from service.tools.registry import register
from service.tools.timeranges import PERIOD_ARG, BadPeriod, resolve_period, resolve_span

_FS = "\x01"
_RS = "\x02"
_notes: str = ""
_notes_at: float = 0.0
_available: bool | None = None
_reason = ""
# The reader's reason_kind for an unreadable Notes ("full_disk_access", …), or "".
_reason_kind = ""
_publication_lock = threading.RLock()
_notes_generation = 0
_notes_origin = "none"
_publication_authority = Authority("native-notes")
_publication_expires_monotonic = 0.0
_issued_snapshot = None
# Notes sync only ONCE A DAY (NotesReader.swift), so before this cache was
# persisted a backend restart left it empty for up to 24h — long enough that
# `build_profile` routinely ran with no notes at all. Restoring on import (and
# treating restored content as fresh, hence _notes_at = now) closes that
# window; the TTL below still purges genuinely stale content as before.
_TTL_SECONDS = 24 * 3600


# Freshness bookkeeping for on-demand lookups (see sync_status.refresh_notes).
#   _snapshot_at          when the data we HOLD was received (restored caches:
#                         the cache file's mtime, so a restart cannot make a
#                         day-old snapshot look new)
#   _snapshot_started_at  when the native read that produced it began (0 = the
#                         app did not say)
#   _received_at / _receipt_*  the latest publish of any kind, including an
#                         "unavailable" one, and when ITS read began
# A publish only proves freshness if its native read STARTED after the lookup
# asked for one: a read already in flight when the request arrives finishes with
# an older view of Notes and must not satisfy it.
_snapshot_at: float = 0.0
_snapshot_started_at: float = 0.0
_received_at: float = 0.0
_receipt_started: float = 0.0
_receipt_available: bool | None = None
_receipt_reason = ""
# When Harbor last wrote to Notes (create_note, append_note, delete_note). Until
# a read that STARTED after it has been published, the held snapshot is known to
# be missing that change, so the next search asks for a fresh read first.
_changed_at: float = 0.0


def mark_notes_changed(now: float | None = None) -> None:
    """Harbor just changed Notes: the held snapshot no longer shows it."""
    global _changed_at
    with _publication_lock:
        _changed_at = max(_changed_at, time.time() if now is None else now)


def notes_change_pending() -> bool:
    """A write since the held snapshot's read began (or an unstamped snapshot)."""
    with _publication_lock:
        return bool(_changed_at) and _snapshot_started_at < _changed_at


# A start stamp may be at most this far ahead of our clock (host clock skew)...
_STAMP_SLACK_S = 5.0
# ...and at most this far behind it: an older stamp is not a read of "now".
_STAMP_MAX_AGE_S = 86400.0


def _clean_stamp(value, now: float) -> float:
    """A usable read-start stamp, or 0.0 (= unstamped).

    The stamp comes from an HTTP body, so it can be anything. A far-future or
    non-finite one would become the "latest accepted read" and every real publish
    after it would look older and be dropped. An unusable stamp is therefore
    treated as no stamp at all: the data is still taken, but it is never proof of
    freshness and never advances the ordering guard.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    try:
        stamp = float(value)
    except (OverflowError, ValueError):
        return 0.0
    if (not math.isfinite(stamp) or stamp > now + _STAMP_SLACK_S
            or stamp < now - _STAMP_MAX_AGE_S):
        return 0.0
    return stamp


def _clean_kind(value) -> str:
    """A reader's reason_kind ("full_disk_access", …) kept only when it is a
    plain identifier; anything else is no kind."""
    value = str(value or "").strip()
    return value if re.fullmatch(r"[a-z_]{1,40}", value) else ""


def notes_unavailable() -> tuple[str, str]:
    """(reason, reason_kind) the reader gave for unreadable Notes, else ("", "")."""
    return ("", "") if _available is not False else (_reason, _reason_kind)


@mutating
def cache_notes(raw: str, available: bool = True, reason: str = "",
                snapshot_started_at: float | None = None, reason_kind: str = "") -> None:
    global _notes, _notes_at, _available, _reason, _reason_kind, _snapshot_at
    global _snapshot_started_at, _received_at, _receipt_started
    global _receipt_available, _receipt_reason
    global _notes_generation, _notes_origin, _publication_expires_monotonic, _issued_snapshot
    with _publication_lock:
        now = time.time()
        started = _clean_stamp(snapshot_started_at, now)
        if started and _receipt_started and started < _receipt_started:
            return
        _publication_authority.withdraw()
        _issued_snapshot = None
        _notes_generation += 1
        _received_at, _receipt_started = now, started or _receipt_started
        _receipt_available, _receipt_reason = available, reason
        _available, _reason = available, reason
        _reason_kind = "" if available else _clean_kind(reason_kind)
        if not available:
            return
        _notes = raw or ""
        _notes_at = _snapshot_at = now
        _snapshot_started_at = started
        _notes_origin = "live"
        body = _notes
        _publication_expires_monotonic = time.monotonic() + _TTL_SECONDS - (now - (started or now))
    # Pending/unready while persistence runs; never hold the source lock over I/O.
    cache_store.save("notes", body)
    with _publication_lock:
        _publication_authority.publish()


def notes_receipt() -> dict:
    """The latest publish from the app, for freshness decisions."""
    return {"received_at": _received_at, "started_at": _receipt_started,
            "available": _receipt_available, "reason": _receipt_reason}


def snapshot_age_seconds(now: float | None = None) -> float | None:
    """Age of the Notes data currently held, or None when there is none."""
    if not _notes.strip() and not _snapshot_at:
        return None
    when = _snapshot_started_at or _snapshot_at
    if not when:
        return None
    return max(0.0, (now if now is not None else time.time()) - when)


def notes_sync_state() -> str:
    if _available is None:
        return "syncing"
    return "ready" if _available else "unavailable"


_notes = cache_store.load("notes")
if _notes:
    _notes_origin = "restored"
    _notes_at = time.time()
    try:
        import os
        _snapshot_at = os.path.getmtime(cache_store._path("notes"))
    except OSError:
        _snapshot_at = _notes_at


@mutating
def _purge_if_expired() -> None:
    global _notes, _notes_at, _available, _notes_generation, _notes_origin, _issued_snapshot
    with _publication_lock:
        if _notes_at and (time.time() - _notes_at) > _TTL_SECONDS:
            _publication_authority.withdraw()
            _issued_snapshot = None
            _notes = ""
            _notes_at = 0.0
            _available = None
            _notes_generation += 1
            _notes_origin = "expired"


# Notes read by script stamp each note with an AppleScript real, written with
# the Mac's own decimal separator: "1,785958494E+9" on a German or French Mac.
_DECIMAL_COMMA = re.compile(r"\s*[+-]?\d+,\d+(?:[eE][+-]?\d+)?\s*")


def _note_stamp(ts_s: str) -> float:
    """float() of a note's stamp, reading a decimal comma as the decimal point."""
    if _DECIMAL_COMMA.fullmatch(ts_s):
        ts_s = ts_s.replace(",", ".")
    return float(ts_s)


@dataclass(frozen=True)
class RawNotesSnapshot:
    generation: int
    origin: str
    body_received_at: float
    body_started_at: float
    latest_receipt: Mapping[str, object]
    records: tuple[Mapping[str, object], ...]
    raw_records: int
    malformed: int
    omitted: int
    raw_digest: str


# The snapshot's byte budget. It was 100_000, about 200 bytes for each of the
# 500 notes the app sends: a few long notes used it up and every later (older)
# note was silently "omitted", so the Brief, proactive to-dos and task evidence
# never saw them. The snapshot stays on this Mac and in memory; each consumer
# applies its own, much smaller budget to what it passes on (task_evidence keeps
# ~1.7 KB, the Brief 100 rows). 8 KB per note across the full 500 is 4 MB, the
# same budget the Messages snapshot uses; 16 MB is the hard ceiling.
_SNAPSHOT_BYTES = 4_000_000
_SNAPSHOT_MAX_BYTES = 16_000_000


def raw_notes_snapshot(*, limit: int = 500, byte_limit: int = _SNAPSHOT_BYTES) -> RawNotesSnapshot:
    """One immutable bounded plaintext view, with held-body and latest receipts.

    Content references identify these local bytes, not native Notes objects.
    The native 500-note carrier cap and unknown checkbox/history coverage mean
    even a clean parse cannot establish an exhaustive Notes inventory.
    """
    if (type(limit) is not int or not 1 <= limit <= 500 or type(byte_limit) is not int
            or not 1 <= byte_limit <= _SNAPSHOT_MAX_BYTES):
        raise ValueError("invalid Notes snapshot bounds")
    global _issued_snapshot
    _purge_if_expired()  # Outer revocation precedes the source lock.
    with _publication_lock:
        raw, generation, origin = _notes, _notes_generation, _notes_origin
        received, started = _snapshot_at, _snapshot_started_at
        receipt = MappingProxyType({"received_at": _received_at, "started_at": _receipt_started,
                                    "available": _receipt_available, "reason": _receipt_reason})
    records, malformed, omitted, used, total = [], 0, 0, 0, 0
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    for index, record in enumerate(raw.split(_RS)):
        if not record.strip():
            continue
        total += 1
        parts = record.split(_FS)
        if len(parts) != 4:
            malformed += 1
            continue
        ts_s, title, folder, body = parts
        try:
            stamp = _note_stamp(ts_s)
            valid = math.isfinite(stamp)
        except (ValueError, OverflowError):
            valid = False
        if not valid:
            malformed += 1
            continue
        size = len(record.encode("utf-8"))
        if len(records) >= limit or used + size > byte_limit:
            omitted += 1
            continue
        used += size
        reference = f"notes-local:{hashlib.sha256(record.encode('utf-8')).hexdigest()}:{index}"
        records.append(MappingProxyType({"modified_at": stamp, "title": title, "folder": folder,
                                        "body": body, "reference": reference, "native_id": None}))
    snapshot = RawNotesSnapshot(generation, origin, received, started, receipt, tuple(records),
                                total, malformed, omitted, digest)
    with _publication_lock:
        if generation == _notes_generation:
            _issued_snapshot = snapshot
    return snapshot


def prepare_publication_witness(snapshot) -> Witness | None:
    """Prepare immediately after capture; only an issued live immutable view qualifies.

    A read can replace this bounded one-capture preparation slot, but never
    invalidates a witness already prepared from the same source publication.
    No bytes or getter callbacks are retained by the resulting memory witness.
    """
    with _publication_lock:
        now = time.time()
        if (type(snapshot) is not RawNotesSnapshot or snapshot is not _issued_snapshot
                or snapshot.origin != "live" or snapshot.generation != _notes_generation
                or _available is not True or _receipt_available is not True
                or snapshot.malformed != 0
                or any(type(v) not in (int, float) or not math.isfinite(v) or not 0 < v <= now
                       for v in (snapshot.body_started_at, snapshot.body_received_at))
                or snapshot.body_started_at != _snapshot_started_at
                or snapshot.body_received_at != _snapshot_at
                or _receipt_started != _snapshot_started_at or _received_at != _snapshot_at):
            return None
        return Witness.combine(_publication_authority.token(clock=LIVE_CLOCK,
            expires_wall=min(snapshot.body_started_at, snapshot.body_received_at)+_TTL_SECONDS,
            expires_monotonic=_publication_expires_monotonic))


def parsed_notes() -> list[dict]:
    """The cached notes as ``{ts, title, folder, body}`` dicts; empty once the cache has expired.

    A plain read for in-memory measurement (the writing profile): it issues no publication
    snapshot and does not touch the Notes receipt or preparation slot."""
    _purge_if_expired()
    return _parse()


def _parse() -> list[dict]:
    out: list[dict] = []
    for record in _notes.split(_RS):
        record = record.strip()
        if not record:
            continue
        parts = record.split(_FS)
        if len(parts) != 4:
            continue
        ts_s, title, folder, body = parts
        try:
            ts = _note_stamp(ts_s)
        except ValueError:
            continue
        out.append({"ts": ts, "title": title.strip(), "folder": folder.strip(),
                     "body": body.strip()})
    return out


def _matches(query: str, title: str, folder: str, body: str) -> bool:
    q = query.lower()
    return q in title.lower() or q in folder.lower() or q in body.lower()


# --- strict named-topic matching (opt-in) -----------------------------------
# A lookup like "what's the order for Amazon" names a TOPIC. Every significant
# term of it has to be present in the note (title, folder and body together, in
# any order and not necessarily adjacent): "Amazon" AND "order". The substring
# path above stays for callers that did not ask for this.
_STOP = frozenset(
    "a an the i me my we our you your is are am was were be been do does did have "
    "has had to of for in on at with and or but it this that what which who how "
    "when where can could would should please remember recall know about tell "
    "said say whats what's any anything".split())
# Words that describe the request ("show my recent notes") rather than the topic.
_META = frozenset("note notes recent recently latest newest list show find search".split())
# Words that ask for what MATTERS rather than naming a topic: "any important
# notes?", "urgent notes". Notes has no importance flag and a note rarely says
# "important", so these are never literal search terms (a lookup for "important"
# used to find nothing). On their own they are an importance browse.
_IMPORTANCE = frozenset("important importance urgent urgently priority priorities".split())
# What a note that marks itself as important tends to say.
_IMPORTANCE_MARK = re.compile(r"\b(?:important|urgent|urgently|priority|asap|deadline)\b|!!", re.I)
# Only these mark a request as a vague browse; "list"/"show"/"find" alone name a
# topic ("to do list", "find my list").
_BROWSE_HINTS = frozenset("note notes recent recently latest newest".split())
_VERBS = frozenset("show find search".split())
# A to-do list asked for by name: "to-do", "todo(s)" or "to do list". A spaced "to do"
# alone is left to the words ("what do I need to do").
_TODO_QUERY = re.compile(r"\bto(?:[-\u2010\u2011]?dos?\b|\s+dos?\s+lists?\b)", re.I)
# A note that is one: a title, folder or line that is just "To-Do", "To Do" or "Todo"
# (a list after it or not), or "to do list" anywhere.
_TODO_NOTE = re.compile(r"^\W*to[-\u2010\u2011\s]?dos?(?:\s+lists?)?\W*$|\bto[-\u2010\u2011\s]?dos?\s+lists?\b",
                        re.I | re.M)


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", (text or "").casefold())


def _tokens(text: str) -> list[tuple[str, bool]]:
    """Words with whether each stands on its own: not split off by an
    apostrophe ("what's" -> "what" + a fragment "s", "I'd" -> "d")."""
    text = (text or "").casefold()
    out = []
    for m in re.finditer(r"\w+", text):
        before = text[m.start() - 1] if m.start() else " "
        after = text[m.end()] if m.end() < len(text) else " "
        out.append((m.group(), before not in "'’" and after not in "'’"))
    return out


_HYPHENS = ("-", "\u2010", "\u2011")


def _terms(query: str, drop: frozenset[str]) -> list[str]:
    """Topic words. A single letter counts when it stands on its own next to
    a topic word ("Vitamin D", "Project X", "plan B"); elsewhere a one-letter
    token is a fragment ("what's") and is dropped. Digits always count."""
    tokens = _tokens(query)

    def word(w: str) -> bool:
        return len(w) > 1 and w not in _STOP and w not in drop and w not in _IMPORTANCE
    kept = []
    for i, (w, alone) in enumerate(tokens):
        kept.append(bool(w.isdigit() or word(w) or (
            len(w) == 1 and w.isalpha() and alone and w not in _STOP
            and any(0 <= j < len(tokens) and tokens[j][1] and word(tokens[j][0]) for j in (i - 1, i + 1)))))
    # A hyphenated word whose parts all count stays one term, "wi-fi", which
    # all_terms_match meets as "wifi" or as every part ("Wi-Fi" vs "wifi").
    text = (query or "").casefold()
    spans = [m.span() for m in re.finditer(r"\w+", text)]
    out = []
    i = 0
    while i < len(tokens):
        j = i
        while j + 1 < len(tokens) and text[spans[j][1]:spans[j + 1][0]] in _HYPHENS:
            j += 1
        if j > i and all(kept[i:j + 1]):
            out.append("-".join(w for w, _ in tokens[i:j + 1]))
        else:
            out.extend(w for (w, _), k in zip(tokens[i:j + 1], kept[i:j + 1]) if k)
        i = j + 1
    return list(dict.fromkeys(out))


def significant_terms(query: str) -> list[str]:
    return _terms(query, _META)


def _fallback_terms(query: str) -> list[str]:
    """Topic words for a query made only of request words ("to do list")."""
    return _terms(query, _VERBS)


def is_importance_query(query: str | None) -> bool:
    """The query asks for what is important / urgent / a priority."""
    return any(w in _IMPORTANCE for w in _words(query or ""))


def _importance_only(query: str | None) -> bool:
    """'important notes' / 'anything urgent?': importance and no topic."""
    if not is_importance_query(query) or significant_terms(query or ""):
        return False
    content = [w for w in _words(query or "") if w not in _STOP and (len(w) > 1 or w.isdigit())]
    return all(w in _META or w in _IMPORTANCE for w in content)


def _marked_important(row: dict) -> bool:
    return bool(_IMPORTANCE_MARK.search(row["title"]) or _IMPORTANCE_MARK.search(row["body"]))


def is_browse_query(query: str | None) -> bool:
    """'recent notes' / 'my notes' name no topic: an explicitly vague browse."""
    if not query or not query.strip():
        return True
    if _importance_only(query):
        return True
    # one-character tokens are fragments ("what's" -> "what", "s"), not words
    content = [w for w in _words(query) if w not in _STOP and (len(w) > 1 or w.isdigit())]
    return (not significant_terms(query) and any(w in _BROWSE_HINTS for w in content)
            and all(w in _META for w in content))


def _has_cjk(term: str) -> bool:
    return any(ord(c) >= 0x2E80 for c in term)


_VOWELS = "aeiouy"
# Words the suffix rules would mangle into something that collides with a
# different word (wedding/wed, evening/even, news/new, feed/fee, ...).
_KEEP = frozenset(
    "news wedding weddings evening evenings morning mornings bed red shed king ring thing "
    "string bring spring sing wing sting this his gas bus yes lens series species feed need "
    "seed speed weed bleed breed heed deed".split())
_IRREGULAR = {"children": "child", "wives": "wife", "paid": "pay", "men": "man",
              "women": "woman", "feet": "foot", "teeth": "tooth", "mice": "mouse", "ran": "run"}


def _end(key: str) -> str:
    """Make y / ie / i endings meet: family, families, tried, try, movie, movies."""
    if key.endswith("ie") and len(key) > 2:
        return key[:-2] + "i"
    if key.endswith("y") and len(key) > 2:
        return key[:-1] + "i"
    return key


@lru_cache(maxsize=65536)
def stem_keys(word: str) -> frozenset[str]:
    """Candidate stems for `word`; two words are 'the same' when their sets meet.

    A set rather than one stem because English spelling is ambiguous in both
    directions: 'used' is use+d but 'ordered' is order+ed; 'running' drops a
    doubled letter but 'calling' does not. Both readings are offered.
    families/family, ordering/ordered/orders, boxes/box, running/run, stories/
    story, studied/study, used/using/use, travelling/travel, movies/movie,
    paid/pay, children/child, deliver/delivery.
    There is deliberately NO prefix matching and no blind 'e' dropping, so
    'order' does not match 'border', 'car' does not match 'care', 'plan' does not
    match 'plane' and 'ord' does not match 'order'.
    """
    if len(word) <= 2 or not word.isalpha():
        return frozenset({word})
    w = _IRREGULAR.get(word, word)
    if w in _KEEP:
        return frozenset({w})
    bases = {w}
    if len(w) > 3:
        if w.endswith("es") and len(w) > 4 and w[:-2].endswith(("x", "z", "s", "ch", "sh", "o")):
            bases = {w[:-1], w[:-2]}
        elif w.endswith("s") and not w.endswith(("ss", "us", "is")):
            bases = {w[:-1]}
    out: set[str] = set()
    for base in bases:
        if base in _KEEP:
            out.add(base)
            continue
        out.add(base)
        if len(base) == 5 and base.endswith("ying"):      # tying, lying, dying
            out.add(base[:-4] + "ie")
        for suffix in ("ing", "ed"):
            if not base.endswith(suffix) or len(base) <= len(suffix) + 1:
                continue
            core = base[:-len(suffix)]
            if not any(c in _VOWELS for c in core):         # thing, string, shed
                continue
            out.discard(base)
            out.add(core)
            out.add(core + "e")                              # used/use, making/make
            # running/run, travelling/travel. Not -ss or -ff: those letters
            # belong to the word (passed/pass, missed/miss, stuffed/stuff),
            # and "pas" or "mis" would be a different word.
            if (len(core) >= 3 and core[-1] == core[-2] and core[-1] not in _VOWELS
                    and core[-1] not in "sf"):
                out.add(core[:-1])
            break
        if base.endswith("ery") and len(base) >= 8:          # delivery/deliver
            out.add(base[:-1])
    return frozenset(_end(k) for k in out)


# A Latin letter with an accent, mapped to the letter without it ("é" -> "e"). Only
# Latin: a Japanese voiced mark or a Hangul syllable is part of the letter itself.
_LATIN_FOLD = {i: unicodedata.normalize("NFD", chr(i))[0]
               for i in (*range(0xC0, 0x250), *range(0x1E00, 0x1F00))
               if unicodedata.normalize("NFD", chr(i))[0] != chr(i)}


def _fold(text: str) -> str:
    """Casefolded without Latin accents, so "cafe" meets "Café" and a composed "é"
    meets a decomposed one (e + U+0301)."""
    return unicodedata.normalize("NFC", text).translate(_LATIN_FOLD).casefold()


def _term_in(term: str, keys: set[str]) -> bool:
    parts = re.split(r"[-\u2010\u2011]", term)
    if len(parts) > 1:
        # A hyphenated query word: its joined spelling, or every part.
        return bool(stem_keys("".join(parts)) & keys or all(stem_keys(p) & keys for p in parts if p))
    return bool(stem_keys(term) & keys)


def all_terms_match(terms: list[str], *texts: str) -> bool:
    # The text as casefolded and as folded: a term matches either. Folding only adds
    # matches ("cafe" meets "Caf\u00e9"); the casefolded reading keeps the ones the query
    # tokenizer relies on ("\u0130zmir" reads as "zmir" on both sides).
    text = " ".join(texts)
    hays = tuple(dict.fromkeys((text.casefold(), _fold(text))))
    keys: set[str] | None = None
    for term in terms:
        forms = tuple(dict.fromkeys((term, _fold(term))))
        if any(_has_cjk(f) for f in forms):
            # No word boundaries in CJK: the old substring behaviour is the right one.
            if not any(f in hay for f in forms for hay in hays):
                return False
            continue
        if keys is None:
            keys = set()
            for hay in hays:
                for w in re.findall(r"\w+", hay):
                    keys |= stem_keys(w)
                # "Wi-Fi" in a note is also the word "wifi".
                for m in re.finditer(r"\w+(?:[-\u2010\u2011]\w+)+", hay):
                    keys |= stem_keys(re.sub(r"[-\u2010\u2011]", "", m.group()))
        if not any(_term_in(f, keys) for f in forms):
            return False
    return True


def _human_age(seconds: float) -> str:
    if seconds < 90:
        return "under a minute"
    minutes = seconds / 60
    if minutes < 90:
        return f"{round(minutes)} minutes"
    hours = minutes / 60
    if hours < 36:
        n = round(hours)
        return f"{n} hour{'s' if n != 1 else ''}"
    n = round(hours / 24)
    return f"{n} days"


_SCOPE = (" Only Notes was searched; Mail, Messages and Calendar were not.")


# How many notes a BROWSE ("what's in my notes?") returns when the model names
# no count, versus a targeted search ("search my notes for latte").
#
# These were one number, 5, and 5 is the right size for a search — the caller
# already narrowed it — but far too thin for a browse. Measured 2026-08-09 on
# "What's in my notes?": the model called search_notes({}) and got exactly 5
# notes back, so the answer listed 5 and closed with "would you like more
# details on any specific note?" while 100 notes sat in the cache. Whether the
# user saw 5 or 12 came down to whether the model happened to reason its way to
# passing a count — the same answer, differing threefold on a coin flip.
#
# Deliberately fixed HERE rather than by telling the model to pass a bigger
# count: date arithmetic aside, this is the same principle as tools/timeranges
# ("Harbor resolves it, not the model"). A good default costs one extra prompt
# block of tokens on a browse (~0.1s by the project's own prompt-token rule)
# and removes a coin flip from the answer.
#
# The search default was 5. Every strict hit carries every term, so they are all
# relevant, and a topic that recurs ("standup", "Lisbon", "tax") routinely has
# more than 5 notes: the 6th and later were cut with nothing saying so. 10 still
# leaves the search clearly narrower than a browse.
_BROWSE_COUNT = 15
_SEARCH_COUNT = 10


def _freshness_prefix(receipt: dict | None) -> str:
    """Caveat for HITS taken from data that is not known to be current."""
    if receipt is None or receipt["status"] == "fresh":
        return ""
    age = receipt.get("age_seconds")
    how = f"a snapshot taken about {_human_age(age)} ago" if age is not None else "an older snapshot"
    why = receipt.get("reason") or "Notes could not be re-read just now"
    return (f"(Heads up: {why.rstrip('.')}. These results come from {how}, "
            "so a note created or edited since may be missing.)\n\n")


def _linux() -> bool:
    from service import hostplatform
    return hostplatform.IS_LINUX


def _reader() -> str:
    return "Harbor reads" if _linux() else "the app reads"


def _strict_miss(shown: str, receipt: dict | None, total: int, scope: str = "",
                 checked: int | None = None) -> str:
    """A truthful miss. Never claims absence the data cannot support."""
    age = snapshot_age_seconds()
    if receipt is not None and receipt["status"] == "fresh":
        if total == 0:
            return (f"Notes was re-read just now (current) and returned no notes at all, so there "
                    f"is nothing to match {shown}{scope}." + _SCOPE)
        if checked is not None and checked != total:
            covered = (f"{checked} of {total} notes were checked (only those{scope}; "
                       f"{_reader()} at most 500)")
        else:
            covered = f"{total} notes were checked ({_reader()} at most 500)"
        return (f"No note matches {shown}{scope} — Notes was re-read just now (current) and "
                f"{covered}." + _SCOPE)
    if receipt is None:
        when = f"about {_human_age(age)} ago" if age is not None else "at an unknown time"
        return (f"I found nothing matching {shown}{scope} in the last Notes snapshot (taken "
                f"{when}), but that snapshot was not re-read for this lookup, so I can't "
                "confirm no such note exists; one created since may be missing.")
    why = receipt.get("reason") or "Notes could not be re-read just now"
    when = f"about {_human_age(age)} old" if age is not None else "of unknown age"
    # The app keeps reading after this lookup gives up (an AppleScript read of
    # a large Notes library can outlast the wait), so the next lookup is likely
    # current. Telling the model to "offer to try again" made it end the turn
    # on a question even when the note was only background for another request
    # (2026-12-09 owner export: "add time to finish <assignment> as well").
    return (f"I found nothing matching {shown}{scope} in the last Notes snapshot ({when}), but "
            f"{why.rstrip('.')}, so I can't confirm no such note exists; one created "
            "since that snapshot may be missing. If the user asked about their notes, say that in "
            "one sentence (Notes is still being re-read, so asking again shortly should work); "
            "if the note was only background for another request, carry on with that request "
            "without it and do not ask about the note.")


async def search_notes_impl(query: str | None = None, count: int | None = None,
                            period: str | None = None, day: str | None = None,
                            strict: bool = False, refresh: bool = False) -> str:
    """`strict` and `refresh` are opt-in; callers that pass neither behave as before.

    strict   every significant term of `query` must match (AND), and a miss is a
             truthful "no matching note" with no unrelated recent-notes fallback
             (kept only for an explicit browse like "recent notes").
    refresh  ask the app for a NEW native read first and say honestly whether the
             data searched is current, stale (with its age), timed out or unavailable.
    """
    receipt: dict | None = None
    # Harbor wrote to Notes since this snapshot was read: re-read before
    # answering, so a note it just created, added to or deleted is reflected.
    if not refresh and notes_change_pending():
        refresh = True
    if refresh:
        from service.assistant.sync_status import refresh_notes
        receipt = await refresh_notes()
    _purge_if_expired()
    if not refresh:
        if _linux():
            if notes_sync_state() == "syncing":
                import asyncio
                from service.providers.notes import folder as notes_folder
                await asyncio.to_thread(notes_folder.read_and_publish)
        else:
            from service.assistant.sync_status import ensure_sources
            await ensure_sources(("notes",))
    have_data = bool(_notes.strip())
    if receipt is not None and receipt["status"] in {"unavailable", "timeout"} and not have_data:
        if receipt["status"] == "unavailable":
            return (f"Harbor could not read Notes right now. {receipt.get('reason', '')} I can't "
                    "tell whether a matching note exists.").strip()
        return ("Harbor could not get a read of your Notes in time, so I can't tell whether a "
                "matching note exists. Try again in a moment.")
    if receipt is None or not have_data:
        if notes_sync_state() == "syncing":
            return "Harbor is still syncing your notes. Try again once the sync finishes."
        if notes_sync_state() == "unavailable":
            from service.tools import access_needed
            fix = access_needed.need("notes", _reason_kind)
            # The reader's reason may already name the setting; say it once.
            if "System Settings" in _reason:
                fix = ""
            return " ".join(part for part in ("Harbor could not read Notes right now.", _reason.strip(), fix) if part)
    if not have_data and not strict:
        return "No notes found in the completed Notes sync."
    rows = _parse()
    rows.sort(key=lambda r: r["ts"], reverse=True)  # most recently modified first
    total = len(rows)
    # `period` (a range) wins over `day` (one day) — same convention as
    # summarize_emails/view_emails/search_browser_history.
    label = None
    if period:
        try:
            start, end, label = resolve_span(period)
        except BadPeriod as e:
            return str(e)
        rows = [r for r in rows if start <= r["ts"] < end]
    elif day:
        try:
            start, end, label = resolve_period(day)
        except BadPeriod as e:
            return str(e)
        rows = [r for r in rows if start <= r["ts"] < end]
    if label is not None and not rows:
        return (_freshness_prefix(receipt) +
                f"No notes modified in {label} — but there are {total} more notes "
                f"outside that range. Call this again with no `period`/`day` to "
                f"browse them.")
    importance = is_importance_query(query)
    topic = (bool(query and query.strip()) and not (strict and is_browse_query(query))
             and not _importance_only(query))
    # An explicit count from the model always wins; otherwise browse wide and
    # search narrow (see _BROWSE_COUNT). A period/day range is itself the
    # scope, so return everything in it unless the caller capped it.
    if count is None:
        count = _SEARCH_COUNT if topic else (None if label is not None else _BROWSE_COUNT)
    note = _freshness_prefix(receipt)
    if importance:
        # Notes has no importance flag: notes that say they matter come first,
        # each group most recent first. Topic matches are sorted again below.
        rows.sort(key=lambda r: not _marked_important(r))
        note += ("(Notes has no importance flag. Notes that say important, urgent, priority, ASAP "
                 "or deadline are listed first, then the most recent.)\n\n")
    if topic and strict:
        terms = significant_terms(query) or _fallback_terms(query)
        # "to do list", "my to-do list", "todo list": the words are request words, "list"
        # or "todo", which miss a note titled "To Do" ("list" misses "To-Do" too). With no
        # other topic word, a to-do note matches as well as whatever the words match.
        todo = (bool(_TODO_QUERY.search(query))
                and all(stem_keys(t) & {"todo", "list"} for t in significant_terms(query)))

        def is_todo(*texts: str) -> bool:
            return todo and (all_terms_match(["todo"], *texts) or any(_TODO_NOTE.search(t) for t in texts))
        if terms:
            matched = [r for r in rows if all_terms_match(terms, r["title"], r["folder"], r["body"])
                       or is_todo(r["title"], r["folder"], r["body"])]
            shown = " and ".join(repr(t) for t in terms) + (" or a to-do note" if todo else "")
            # a note whose title carries every term is the better answer
            matched.sort(key=lambda r: (not (all_terms_match(terms, r["title"]) or is_todo(r["title"])),
                                        importance and not _marked_important(r)))
        else:
            matched = [r for r in rows if _matches(query, r["title"], r["folder"], r["body"])
                       or is_todo(r["title"], r["folder"], r["body"])]
            shown = repr(query.strip())
        if not matched:
            return _strict_miss(shown, receipt, total, f" in {label}" if label else "", len(rows))
        rows = matched
    elif topic:
        matched = [r for r in rows if _matches(query, r["title"], r["folder"], r["body"])]
        if matched:
            rows = matched
        else:
            count = max(count, 10)
            note += (f"(no exact match for {query!r} — showing your most recent notes "
                     "below so you can look through them yourself)\n\n")
    if not rows:
        return "No notes found."
    rows = rows[:count]
    blocks = []
    for r in rows:
        # A note the reader could not date arrives as 0: say so, not "1970".
        when = (time.strftime("%a %b %-d, %Y %-I:%M %p", time.localtime(r["ts"]))
                if r["ts"] > 0 else "unknown")
        folder = f" [{r['folder']}]" if r["folder"] else ""
        blocks.append(f"Title: {r['title']}{folder}\nModified: {when}\n\n{r['body']}")
    return note + "\n\n---\n\n".join(blocks)


@register(
    "search_notes",
    "Get the RAW, verbatim content of the user's Notes.app notes — not a "
    "summary. Use when the user asks about something they wrote down or saved "
    "in Notes: a list, an idea, a code/password they jotted, project notes, "
    "etc. Pass `query` to search titles/folders/body for a keyword. Pass "
    "`period` for a date RANGE ('this month', 'last week') or `day` for one "
    "specific day ('today', 'yesterday', 'YYYY-MM-DD') when the user NAMED a "
    "time — 'notes from last week', 'what did I write down today'. Omit both "
    "for a question with no time in it to get the most recently modified "
    "notes. A search needs EVERY significant word of `query` to appear in the "
    "note (any order); a miss means no matching note — the result says whether "
    "Notes was re-read just now or only a snapshot of known age was searched, "
    "so report it truthfully and never swap in unrelated notes. Covers roughly "
    "the 500 most recent notes.",
    {"type": "object",
     "properties": {
         "query": {"type": "string", "description": "keyword to search for in title, folder, or body"},
         "period": PERIOD_ARG,
         "day": {"type": "string",
                 "description": "'today', 'yesterday', or 'YYYY-MM-DD' — scope to notes modified that day"},
         "count": {"type": "integer",
                   "description": "max notes to return in full — omit it and Harbor picks a sensible number"},
     }},
    category="notes_read",
)
async def search_notes(query: str | None = None, count: int | None = None,
                       period: str | None = None, day: str | None = None) -> str:
    # The model-facing lookup is strict and asks for a fresh read whenever it was
    # given something to look for; an empty call is a plain browse of the cache.
    named = bool(query and query.strip())
    return await search_notes_impl(query, count, period, day, strict=named, refresh=named)

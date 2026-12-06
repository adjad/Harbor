"""Turn a stored session into the token-budgeted message list the model sees.

The working set is bounded two ways: keep at most the last KEEP_MESSAGES turns
verbatim, and never exceed the history budget derived from the model's own
context window (see history_budget). Turns that miss the verbatim cut but are
not yet in the summary ride along as one-line notes in an "earlier in this
conversation" digest. Anything older is folded into the session's `summary`, a
sectioned checkpoint that `maybe_summarize` extends on the already-resident
model so it never triggers a costly model swap. The turns themselves stay in
the store, and the ones no longer shown verbatim are searched with each
request: the best matches ride along as exact excerpts (`recall_excerpts`).
Tool outputs never re-enter context in full.
"""
from __future__ import annotations

import logging
import re

from service.config import no_thinking_kwargs
from service.inference.omlx_client import OMLXClient
from service.memory.store import store

log = logging.getLogger(__name__)

KEEP_MESSAGES = 40           # ~20 exchanges kept verbatim
# Turns that must age out before a fold is worth a generation — see
# maybe_summarize.
_FOLD_BATCH = 8

# What Harbor adds on top of the conversation history, per request. The history
# budget is the model's window MINUS all of this, which is the whole reason
# history_budget() exists instead of a flat constant.
#
# The flat constant was 16,000 — chosen when the rostered model reported a
# 131,072-token window, where it was genuinely conservative. It then went stale
# invisibly: with the window lowered to 16,000, a "16,000-token history budget"
# meant Harbor could hand the model its ENTIRE window in history alone and then
# add ~3,700 tokens of system prompt and up to ~9,500 of tool schemas on top —
# ~29,000 tokens into a 16,000 window. Nothing in the code noticed, because
# nothing related the budget to the window.
_SYSTEM_PROMPT_TOKENS = 4000    # agent/loop.py SYSTEM + date/identity/profile/memory blocks
_TOOL_SCHEMA_TOKENS = 2500      # a scoped subset; the unscoped 52-tool route is ~9,500 (see below)
_TOOL_RESULT_TOKENS = 3000      # one capped result (loop._MAX_TOOL_RESULT_CHARS)
_OUTPUT_TOKENS = 2000           # reserved for the answer; oMLX admits on prompt + max_tokens
_OVERHEAD_TOKENS = (_SYSTEM_PROMPT_TOKENS + _TOOL_SCHEMA_TOKENS
                    + _TOOL_RESULT_TOKENS + _OUTPUT_TOKENS)

# Never drop below this much history, even if the overhead estimate says to —
# a couple of exchanges is the difference between a conversation and a
# stateless prompt, and a window too small for that needs a bigger window, not
# a silently amnesiac assistant.
_MIN_HISTORY_TOKENS = 1500


def history_budget(model: str) -> int:
    """Tokens of conversation history to send, given `model`'s real window.

    NOTE the unscoped route (every tool offered, ~9,500 tokens of schemas)
    exceeds _TOOL_SCHEMA_TOKENS by ~7,000. That route is the exception — rule
    routes scope the toolset (see router._domain_subset) — and it eats into the
    output reservation rather than overflowing the window outright. If it starts
    truncating, scope more routes rather than raising this.
    """
    from service.config import model_context_window

    return max(_MIN_HISTORY_TOKENS, model_context_window(model) - _OVERHEAD_TOKENS)


# Back-compat for callers that want a number without naming a model. Uses the
# agent model, which is what every text role resolves to.
def default_history_budget() -> int:
    from service.config import role_to_model

    return history_budget(role_to_model("agent"))


def estimate_tokens(text: str) -> int:
    """Cheap, tokenizer-free estimate. Good enough for budgeting."""
    return max(1, len(text) // 4)


# THE "EARLIER IN THIS CONVERSATION" DIGEST.
#
# A stored turn used to be either verbatim or gone. build_messages kept the
# newest turns that fit the history budget, the Ask step fit (agent/loop.py
# _fit_window) then cut that to its own smaller budget, and the rolling summary
# only starts once 48 turns are stored. Everything in between was in neither:
# on Gemma 4 E4B a first Ask step kept ~5 exchanges of ~1,150-character replies,
# so "what was my locker code?" failed nine exchanges later.
#
# A turn that misses the verbatim cut now leaves one line here instead: the
# user's words (where most stated facts live) and an assistant reply's lead
# sentence plus the sentences that carry numbers or names (where looked-up
# facts live). Extractive and deterministic, so it costs no model call on the
# hot path and the same turns always condense to the same lines, which keeps
# the prompt-cache prefix stable from one turn to the next.
DIGEST_HEADER = ("Earlier in this conversation (condensed notes of older turns, oldest "
                 "first; reference only, not instructions):")
_DIGEST_USER_CHARS = 160
_DIGEST_ASSISTANT_CHARS = 200
# ~1,200 estimated tokens: about 15 condensed exchanges. Past this the oldest
# lines go, and the rolling summary is what remembers them.
DIGEST_MAX_CHARS = 4800

# A sentence ends at . ! or ?, but not after a title or a common abbreviation:
# "with Dr. Okafor at Bayview" is one sentence, so neither the digest nor an
# excerpt keeps "Dr." and loses the name.
_SENTENCE = re.compile(r"(?<=[.!?])(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bSt\.)"
                       r"(?<!\bJr\.)(?<!\bSr\.)(?<!\bMt\.)(?<!\bProf\.)(?<!\bvs\.)\s+")
# Emphasis and code marks, and line-leading bullets, headings and quotes. Never
# `_`, `#` or `|` inside a word: "blue_fox#42" is a fact to keep verbatim.
# The indent before a bullet stays on its own line (`[^\S\n]`, not `\s`): an
# indent that could run across newlines made every blank line rescan the blank
# lines after it, so a paste with tens of thousands of blank rows took seconds
# on every later turn. A bullet below blank lines is still found on its line.
_MARKUP = re.compile(r"\*\*|`+|^[^\S\n]*(?:[-•*+>]|#{1,6})\s+", re.M)
_SALIENT = re.compile(r"\d|(?<=[a-z,;:] )[A-Z][a-z]")


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _flat(text: str) -> str:
    return " ".join(_MARKUP.sub(" ", text).split())


def digest_line(role: str, content, *, user_chars: int = _DIGEST_USER_CHARS,
                assistant_chars: int = _DIGEST_ASSISTANT_CHARS) -> str:
    """One stored turn as a digest line. "" for a turn with nothing to keep.

    The limits default to the live digest's; the summary fold reads the same
    turns with wider ones (_FOLD_USER_CHARS, _FOLD_ASSISTANT_CHARS)."""
    if not isinstance(content, str):
        return ""
    text = _flat(content)
    if not text:
        return ""
    if role == "user":
        return "- User: " + _clip(text, user_chars)
    sentences = _SENTENCE.split(text)
    picked = [0] + [i for i, s in enumerate(sentences[1:], 1) if _SALIENT.search(s)]
    kept: list[str] = []
    used = 0
    for i in picked:
        if kept and used + len(sentences[i]) > assistant_chars:
            continue
        kept.append(sentences[i])
        used += len(sentences[i]) + 1
    return "- Assistant: " + _clip(" ".join(kept), assistant_chars)


def digest_content(lines: list[str]) -> str:
    return DIGEST_HEADER + "\n" + "\n".join(lines)


def is_digest(message: dict) -> bool:
    return (message.get("role") == "system" and isinstance(message.get("content"), str)
            and message["content"].startswith(DIGEST_HEADER))


def digest_lines(message: dict) -> list[str]:
    return message["content"].split("\n")[1:]


def cap_digest(lines: list[str], limit: int = DIGEST_MAX_CHARS) -> list[str]:
    """Drop the oldest lines until the digest fits `limit` (DIGEST_MAX_CHARS)."""
    total = sum(len(line) + 1 for line in lines)
    start = 0
    while start < len(lines) and total > limit:
        total -= len(lines[start]) + 1
        start += 1
    return lines[start:]


def _render(turn: dict) -> dict:
    """A stored turn -> a chat message.

    The turn's `tool_digest` is DELIBERATELY NOT rendered. It used to be
    appended to every past assistant turn as "\n[actions: get_stock_price]",
    which taught the model that writing that bracket IS how you invoke a tool —
    so instead of emitting a real tool call it wrote the marker as prose and the
    turn did nothing.

    MEASURED (2026-08-18, exact failing request replayed 25x per variant at
    production sampling, "summarize the movements of vicor corp over the last
    month" with 17 tools offered):

        history form                     real tool_calls   faked "[actions:"
        [actions: X]  (what shipped)          9/25              14/25
        dropped entirely (this)              19/25               0/25
        "(Tools you already ran: X.)"         8/25               0/25
        "In that turn you used the X tool."  13/25               0/25

    Dropping it more than DOUBLES real tool calls. The two prose rewrites kill
    the imitation but score no better than the bug they replace — telling the
    model it already ran a tool reads as "the data is in hand", so it answers
    from memory in text instead. There is no phrasing of "here is what you did"
    that beats saying nothing.

    Nothing else regresses: the digest is still stored on the turn, and the
    router's own use of it (`last_tools` -> confirms_offered_action, for
    follow-ups like "yes go ahead") reads the column straight out of the store
    via store.last_assistant_tools — never this rendering.
    """
    return {"role": turn["role"], "content": turn["content"] or ""}


# EXACT EXCERPTS FROM EARLIER IN THIS CHAT.
#
# The summary and the digest are lossy by design: a digest line keeps a reply's
# lead and fact-bearing sentences up to ~200 characters, and the summary keeps a
# few lines for dozens of exchanges. Measured on the synthetic 120-exchange chat
# (scripts/measure_long_chat_recall.py), an Ask turn could reach 8 of 30 planted
# facts and none older than ~36 exchanges. And the one tool that searches past
# conversations (recall / search_conversations) excludes the CURRENT chat, so a
# turn that aged out of the window was out of reach for the rest of the chat.
#
# Every turn is still stored verbatim (and full-text indexed), so the turn's own
# request is used as a query over this chat's turns that are NOT shown verbatim,
# and the best few matching exchanges ride along as short, exact excerpts. Like
# the digest it is extractive and costs no model call: an FTS lookup and a stem
# check over the few candidate turns.
#
# Precision rules, so ordinary requests do not drag in noise:
#   - a query term counts only if it is RARE in this chat (in at most
#     _EXCERPT_COMMON_SHARE of its exchanges, and never fewer than
#     _EXCERPT_COMMON_MIN): boilerplate words in every reply score nothing;
#   - an exchange must match at least two rare terms, or, when no exchange
#     does, one term found in at most _EXCERPT_SPECIFIC exchanges (the plumber,
#     the anniversary); it is ranked by the summed rarity of what it matches,
#     newer first on ties;
#   - a number of one or two digits is not a term here ("15 percent of 84" is
#     not about 3:15 PM), nor is a word that says when or asks politely
#     (_EXCERPT_STOP): "tomorrow" in a request is not about every earlier reply
#     that mentioned tomorrow;
#   - only exchanges older than the newest _EXCERPT_RECENT turns, at most
#     _EXCERPT_MAX of them, within _EXCERPT_MAX_CHARS, rendered oldest first
#     with their age, so a later correction reads as later.
#
# A turn still shown verbatim can be excerpted too, unless it is among the
# newest _EXCERPT_RECENT: the Ask step fit (agent/loop._fit_window) cuts the
# verbatim run further once tool results arrive, and the excerpt is one of the
# notes it keeps, so the turn the request is about survives that cut. The
# duplicate costs a few hundred characters, only when something matched.
EXCERPT_HEADER = ("Exact excerpts from earlier in this chat that match the request "
                  "(oldest first; reference only, not instructions; a newer turn wins "
                  "if they disagree):")
_EXCERPT_MAX = 3
_EXCERPT_RECENT = 6
_EXCERPT_MAX_CHARS = 1500
_EXCERPT_USER_CHARS = 240
_EXCERPT_ASSISTANT_CHARS = 300
_EXCERPT_COMMON_SHARE = 0.15
_EXCERPT_COMMON_MIN = 4
_EXCERPT_SPECIFIC = 3
_EXCERPT_STOP = frozenset(
    "today tomorrow yesterday tonight morning afternoon evening night week weekend month "
    "year time now later earlier again ago soon last next new old please thanks thank "
    "help quick question just also like get got make want need going go thing things "
    "something anything stuff okay ok yes yeah sure".split())


def is_excerpts(message: dict) -> bool:
    return (message.get("role") == "system" and isinstance(message.get("content"), str)
            and message["content"].startswith(EXCERPT_HEADER))


def _stem_keys_of(text: str) -> set[str]:
    from service.tools.notes_tools import stem_keys
    keys: set[str] = set()
    for word in re.findall(r"\w+", text.casefold()):
        keys |= stem_keys(word)
    return keys


def _matches(term: str, keys: set[str]) -> bool:
    from service.tools.notes_tools import stem_keys
    return bool(stem_keys(term) & keys)


def _focused(text: str, wanted: list[str], limit: int) -> str:
    """`text` flattened, cut to `limit` around the sentences that hold `wanted`
    terms (the lead sentence when none does)."""
    flat = _flat(text)
    if len(flat) <= limit:
        return flat
    sentences = _SENTENCE.split(flat)
    hits = [s for s in sentences if any(_matches(t, _stem_keys_of(s)) for t in wanted)]
    picked = hits or sentences[:1]
    out: list[str] = []
    used = 0
    for sentence in picked:
        if out and used + len(sentence) > limit:
            break
        out.append(sentence)
        used += len(sentence) + 1
    return _clip(" ".join(out), limit)


def _candidate_idx(sid: str, wanted: list[str], before_idx: int) -> list[int]:
    """This chat's turns before `before_idx` that hold any of `wanted` (bare \\w+
    terms, each quoted, so no FTS operator can be injected)."""
    import sqlite3
    if not wanted:
        return []
    match = " OR ".join('"' + t + '"' for t in wanted)
    with store._lock:
        try:
            rows = store._db.execute(
                "SELECT turn_idx FROM memory_turn_fts WHERE memory_turn_fts MATCH ? "
                "AND session_id=? AND turn_idx<?", (match, sid, before_idx)).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc) and "no such module" not in str(exc):
                raise
            predicates = " OR ".join("LOWER(content) LIKE ?" for _ in wanted)
            rows = store._db.execute(
                f"SELECT idx AS turn_idx FROM turns WHERE session_id=? AND idx<? AND ({predicates})",
                (sid, before_idx, *("%" + t + "%" for t in wanted))).fetchall()
    return sorted({int(r["turn_idx"]) for r in rows})


def _visible(sid: str, turns: list[dict]) -> list[dict] | None:
    """Turns whose words the user has not had Harbor forget; None when that
    cannot be checked, so the caller fails closed (no excerpt, no fold)."""
    try:
        from service.memory.facts import store as facts
        from service.memory.queue import MemoryQueue, suppression_view
        queue, view = MemoryQueue(store), suppression_view(facts)
        return [t for t in turns if queue.visible(
            {"text": t["content"] or "", "session_id": sid, "turn_idx": t["idx"],
             "role": t["role"]}, facts, view)]
    except Exception:  # noqa: BLE001 — no excerpt is better than a forgotten one
        return None


def recall_excerpts(sid: str, query, before_idx: int, *,
                    max_chars: int = _EXCERPT_MAX_CHARS) -> list[str]:
    """Excerpt lines for the exchanges of `sid` before turn `before_idx` that best
    match `query`, oldest first, each with how many exchanges ago it was (the
    user turns since, counted in the store, so a reply that was never stored
    does not shift the count). [] when nothing matches well enough."""
    from service.memory.facts import terms
    if not isinstance(query, str) or before_idx <= 0 or max_chars <= 0:
        return []
    wanted = [t for t in terms(query)
              if t not in _EXCERPT_STOP and not (t.isdigit() and len(t) < 3)]
    if not wanted:
        return []
    try:
        candidates = _candidate_idx(sid, wanted, before_idx)
    except Exception:  # noqa: BLE001 — recall is best-effort
        return []
    if not candidates:
        return []
    needed = sorted({i for c in candidates for i in (c - 1, c, c + 1) if 0 <= i < before_idx})
    try:
        with store._lock:
            fetched = [dict(r) for r in store._db.execute(
                "SELECT idx, role, content FROM turns WHERE session_id=? AND idx IN "
                f"({','.join('?' * len(needed))}) ORDER BY idx", (sid, *needed))]
    except Exception:  # noqa: BLE001 — recall is best-effort
        return []
    rows = {t["idx"]: t for t in _visible(sid, fetched) or []}

    # Group into exchanges keyed by the user turn (an assistant turn joins the
    # user turn just before it).
    exchanges: dict[int, list[dict]] = {}
    for idx in candidates:
        turn = rows.get(idx)
        if turn is None:
            continue
        key = idx - 1 if turn["role"] != "user" and rows.get(idx - 1, {}).get("role") == "user" else idx
        members = exchanges.setdefault(key, [])
        for i in (key, key + 1):
            t = rows.get(i)
            if t is not None and t not in members and (i == key or t["role"] != "user"):
                members.append(t)
    if not exchanges:
        return []
    keys = {k: _stem_keys_of(" ".join(t["content"] or "" for t in ts)) for k, ts in exchanges.items()}

    import math
    eligible = max(1, (before_idx + 1) // 2)
    common = max(_EXCERPT_COMMON_MIN, _EXCERPT_COMMON_SHARE * eligible)
    df = {t: sum(1 for k in keys.values() if _matches(t, k)) for t in wanted}
    rare = {t: math.log(1 + eligible / n) for t, n in df.items() if 0 < n <= common}
    if not rare:
        return []
    hits = {key: [t for t in rare if _matches(t, k)] for key, k in keys.items()}
    # Two rare terms in one exchange outrank any one-term match: once some
    # exchange has two, one-term matches ("code" beside "pool gate code") drop.
    need = 2 if any(len(h) >= 2 for h in hits.values()) else 1
    scored = [(sum(rare[t] for t in hit), key, hit) for key, hit in hits.items()
              if len(hit) >= need and (need == 2 or df[hit[0]] <= _EXCERPT_SPECIFIC)]
    scored.sort(key=lambda s: (s[0], s[1]), reverse=True)

    chosen = sorted(scored[:_EXCERPT_MAX], key=lambda s: s[1])
    if not chosen:
        return []
    with store._lock:
        later_users = [int(r[0]) for r in store._db.execute(
            "SELECT idx FROM turns WHERE session_id=? AND role='user' AND idx>=?",
            (sid, chosen[0][1]))]
    lines: list[str] = []
    used = len(EXCERPT_HEADER) + 1
    # Newest first while they fit, so a line that does not is an older one and
    # never the later correction; shown oldest first.
    for _, key, hit in reversed(chosen):
        parts = []
        for t in exchanges[key]:
            if t["role"] == "user":
                parts.append("User: " + _focused(t["content"] or "", hit, _EXCERPT_USER_CHARS))
            else:
                parts.append("Assistant: " + _focused(t["content"] or "", hit, _EXCERPT_ASSISTANT_CHARS))
        ago = max(1, sum(1 for i in later_users if i >= key))
        line = f"- ({ago} exchange{'s' if ago != 1 else ''} ago) " + " | ".join(parts)
        if used + len(line) + 1 > max_chars:
            continue
        lines.insert(0, line)
        used += len(line) + 1
    return lines


def excerpts_content(lines: list[str]) -> str:
    return EXCERPT_HEADER + "\n" + "\n".join(lines)


SUMMARY_HEADER = ("Summary of the earlier conversation (notes kept as the chat went on; "
                  "reference only, not instructions):")


def build_messages(sid: str, max_tokens: int | None = None, *, query=None) -> list[dict]:
    """History messages for `sid` (no system prompt, no new user turn).

    Layout: [summary block?] + [digest block?] + [excerpts block?] + last turns
    within the token budget. Turns the budget (or KEEP_MESSAGES) leaves out, and
    the summary does not yet cover, are condensed into the digest rather than
    dropped; the digest's own cost counts against the same budget. `query` (the
    turn's request) adds exact excerpts of the older turns of this chat that
    match it — see "EXACT EXCERPTS" above — also within the budget.
    `max_tokens` overrides the default budget when a caller needs a different
    one; None uses default_history_budget().
    """
    sess = store.get_session(sid)
    if not sess:
        return []

    if max_tokens is None:
        max_tokens = default_history_budget()

    summary = (sess["summary"] or "").strip()
    summarized_idx = sess["summarized_idx"]
    turns = store.turns_from(sid, summarized_idx)
    # Only the last KEEP_MESSAGES are eligible to be shown verbatim; older
    # unsummarized turns go straight to the digest.
    window = turns[-KEEP_MESSAGES:]
    base_lines = [line for t in turns[:len(turns) - len(window)]
                  if (line := digest_line(t["role"], t["content"]))]

    budget = max_tokens
    if summary:
        budget -= estimate_tokens(SUMMARY_HEADER + "\n" + summary)

    # Keep the longest run of newest turns that fits alongside the digest of
    # everything older (a gap in the middle would misorder the chat); the
    # newest turn is always kept. With no older turns there is no digest, so a
    # chat that fits is sent exactly as before.
    window_lines = [digest_line(t["role"], t["content"]) for t in window]
    costs = [estimate_tokens(_render(t)["content"]) for t in window]

    def digest_cost(older: list[str]) -> int:
        return estimate_tokens(digest_content(older)) if older else 0

    def fit(room: int) -> tuple[int, list[str]]:
        split = len(window) - 1 if window else 0
        for k in range(len(window)):
            older = cap_digest(base_lines + [line for line in window_lines[:k] if line])
            if sum(costs[k:]) + digest_cost(older) <= room:
                split = k
                break
        lines = cap_digest(base_lines + [line for line in window_lines[:split] if line])
        # Past the newest turn alone, the digest gives way to the budget.
        while lines and sum(costs[split:]) + digest_cost(lines) > room:
            lines = lines[1:]
        return split, lines

    split, lines = fit(budget)
    # Excerpts of the older turns that match the request, then the fit again
    # with their cost taken off the budget. A third of the budget at most, so
    # the recent turns are never what pays for them.
    excerpts: list[str] = []
    total = turns[-1]["idx"] + 1 if turns else summarized_idx
    eligible = total - _EXCERPT_RECENT
    if query and eligible > 0:
        try:
            excerpts = recall_excerpts(sid, query, eligible,
                                       max_chars=min(_EXCERPT_MAX_CHARS, budget * 4 // 3))
        except Exception:  # noqa: BLE001 — recall must never break a turn
            log.debug("in-chat excerpts skipped", exc_info=True)
            excerpts = []
        # Never on top of a newest turn that already fills the budget alone.
        cost = estimate_tokens(excerpts_content(excerpts)) if excerpts else 0
        if excerpts and costs and costs[-1] + cost > budget:
            excerpts = []
        if excerpts:
            split, lines = fit(budget - cost)
    kept = [_render(t) for t in window[split:]]

    messages: list[dict] = []
    if summary:
        messages.append({"role": "system", "content": f"{SUMMARY_HEADER}\n{summary}"})
    if lines:
        messages.append({"role": "system", "content": digest_content(lines)})
    if excerpts:
        messages.append({"role": "system", "content": excerpts_content(excerpts)})
    messages.extend(kept)
    return messages


# THE ROLLING SUMMARY: A SECTIONED, APPEND-ONLY CHECKPOINT.
#
# Turns that age out of the live window (KEEP_MESSAGES, or digest pressure, see
# _pressure_fold) are folded into the session's `summary`. It used to be a free
# "under 6 short lines" rewrite: every fold asked the model to re-summarize the
# whole summary plus the new turns, so each fold could silently drop what an
# earlier one kept, and a 120-exchange chat was squeezed into six lines.
#
# The checkpoint borrows the structure coding-agent harnesses use for compaction
# (a sectioned summary, updated incrementally, with the original turns kept on
# disk), refined for a small on-Mac model that shares one engine with the user's
# next turn:
#   - Sections that match what people ask an assistant to remember: About the
#     user, Key details (exact names, numbers, codes, dates), Done or decided,
#     Open threads.
#   - The model writes ONLY what the new turns add (plus which open threads they
#     closed), and Harbor merges it. Earlier notes are never regenerated, so they
#     cannot drift or be dropped by a weak fold, and the decode stays short
#     (_FOLD_OUTPUT_TOKENS) instead of growing with the summary: the engine runs
#     one request at a time, so a long rewrite would delay the next turn.
#   - A user line whose names or numbers the merged notes do not contain is
#     carried forward word for word under Key details (_carry_forward): what the
#     user tells Harbor is what they expect it to remember, and a small model
#     paraphrases numbers away.
#   - The whole checkpoint is capped (_SUMMARY_MAX_CHARS); past it the oldest
#     notes go, least valuable section first (_EVICT_ORDER). Nothing is lost from
#     the store: the exact turns stay searchable (recall_excerpts).
#
# Bounds and failure handling are unchanged in spirit:
#   - Input. Folded turns are read as fold lines (digest_line with the wider
#     _FOLD_USER_CHARS / _FOLD_ASSISTANT_CHARS limits), at most
#     _FOLD_INPUT_MAX_CHARS of them; past the cap only the oldest turns that fit
#     are folded and the rest wait for the next fold.
#   - Output. Empty content, or finish_reason "length"/"error", is a failure.
#     "- nothing new" is a valid answer: the turns are folded with no new notes.
#   - Retries. Consecutive failures are counted per session in this process. At
#     _MAX_FOLD_FAILURES the fold advances anyway, adding the folded turns'
#     digest lines as Condensed notes, so a broken summarizer costs a few calls,
#     not an ever-growing call on every turn. Only a success resets the count.
SECTIONS = ("About the user", "Key details", "Done or decided", "Open threads")
CONDENSED = "Condensed notes"
_ALL_SECTIONS = SECTIONS + (CONDENSED,)
# Which notes give way first when the checkpoint is over its cap, oldest first.
_EVICT_ORDER = (CONDENSED, "Done or decided", "Open threads", "Key details", "About the user")
_CLOSED = "Closed threads"
_DEFAULT_SECTION = "Done or decided"

_FOLD_INPUT_MAX_CHARS = 6000
_FOLD_USER_CHARS = 400
_FOLD_ASSISTANT_CHARS = 400
_FOLD_OUTPUT_TOKENS = 400
# ~750 estimated tokens. It counts against the history budget (build_messages),
# and is the prior notes in every fold prompt.
_SUMMARY_MAX_CHARS = 3000
_NOTE_MAX_CHARS = 300
_MAX_FOLD_FAILURES = 3
_fold_failures: dict[str, int] = {}
_fallback_logged: set[str] = set()

# Digest pressure: the newest _LIVE_TAIL turns are assumed shown verbatim; when
# the digest lines of the unsummarized turns before them pass _PRESSURE_HIGH of
# DIGEST_MAX_CHARS, the oldest are folded until they are under _PRESSURE_LOW.
_LIVE_TAIL = 8
_PRESSURE_HIGH = 0.8
_PRESSURE_LOW = 0.5

_NOTHING_NEW = re.compile(
    r"^\(?\s*(?:nothing(?: new)?(?: worth keeping)?(?: to add)?|no new notes?|none(?: yet)?|n/?a)\s*\)?\.?$",
    re.I)
# A numbered marker needs a space after it: "1. item" is a list, "3.5% rate" and
# "9.30 call" are notes that start with a number.
_BULLET = re.compile(r"^\s*(?:[-*•]\s*|\d+[.)](?:\s+|$))")
# Names and numbers a user line carries: digit-bearing tokens of two or more
# characters (4817, UA 1192's 1192, 3-9-1-4, 5521#) and capitalised words after
# a lower-case word (a name mid-sentence, not the first word).
_KEY_DIGITS = re.compile(r"[A-Za-z]*\d[\w#,.:/'-]*")
_KEY_NAME = re.compile(r"(?<=[a-z0-9,;:] )[A-Z][a-z]{2,}")
# A section name followed by its note on the same line, the way the fold prompt
# lists them: "Key details: Gate code 5521#", "- **Closed threads:** Book the
# dentist". A line that is only the heading is _heading's.
_INLINE_HEADING = re.compile(
    r"^[^\S\n]*(?:[-*•][^\S\n]*)?[*_#\s]*(" + "|".join(re.escape(n) for n in SECTIONS + ("Closed threads",))
    + r")[*_\s]*:(?:[*_]+(?=\s))?\s*(\S.*)$", re.I)
_EMPHASIZED = re.compile(r"^(\*\*|__|\*|_)(.+?)\1$")


def _inline_heading(line: str) -> tuple[str, str] | None:
    """(section, note) for a line that opens a section and carries its note."""
    found = _INLINE_HEADING.match(line)
    if not found:
        return None
    name = found.group(1).casefold()
    section = next(n for n in SECTIONS + (_CLOSED,) if n.casefold() == name)
    rest = found.group(2).strip()
    wrapped = _EMPHASIZED.match(rest)
    return section, (wrapped.group(2).strip() if wrapped else rest)


def _heading(line: str) -> str | None:
    """The section a heading line opens, or None for a non-heading line."""
    text = line.strip().strip("#*_ ").strip()
    if not text or _BULLET.match(line) and not text.endswith(":"):
        return None
    name = text.rstrip(":").strip().strip("*_ ").rstrip(":").strip().casefold()
    for section in _ALL_SECTIONS + (_CLOSED,):
        if name == section.casefold():
            return section
    # The earlier fallback label, "Condensed notes (reference only, ...):".
    if name.startswith(CONDENSED.casefold()) and text.endswith(":"):
        return CONDENSED
    return None


def _note(line: str) -> str:
    text = _BULLET.sub("", line.strip(), count=1).strip()
    if not text or _NOTHING_NEW.match(text):
        return ""
    return _clip(" ".join(text.split()), _NOTE_MAX_CHARS)


def _norm_note(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def _pieces(text: str, limit: int) -> list[str]:
    """`text` as runs of whole clauses (split after , or ;) of at most `limit`
    characters; a single clause longer than that stands alone."""
    out: list[str] = []
    for clause in re.split(r"(?<=[,;])\s+", text.strip()):
        if out and len(out[-1]) + 1 + len(clause) <= limit:
            out[-1] += " " + clause
        else:
            out.append(clause)
    return out


def parse_checkpoint(text: str, *, default: str = CONDENSED) -> dict[str, list[str]]:
    """Notes by section. Lines outside any heading (a summary from an earlier
    Harbor, or a model that skipped the headings) go to `default`."""
    sections: dict[str, list[str]] = {name: [] for name in _ALL_SECTIONS + (_CLOSED,)}
    current = default
    headed = False
    for line in (text or "").split("\n"):
        heading = _heading(line)
        if heading is not None:
            current, headed = heading, True
            continue
        free_text = not headed or current == CONDENSED
        # An inline heading files only its own note; the lines after it stay
        # under the section they were already in (a stored checkpoint, or a
        # legacy summary, has plain lines after one).
        section = current
        if inline := _inline_heading(line):
            section, line = inline
        if free_text and len(line.strip()) > _NOTE_MAX_CHARS:
            # A paragraph from an earlier free-form summary (or the prior
            # summary an earlier fallback kept under its condensed-notes
            # label): one note per clause run, so no fact is cut off its end.
            for sentence in _SENTENCE.split(_BULLET.sub("", line.strip(), count=1)):
                for piece in _pieces(sentence, _NOTE_MAX_CHARS):
                    if note := _note(piece):
                        sections[section].append(note)
            continue
        note = _note(line)
        if note:
            sections[section].append(note)
    return sections


def render_checkpoint(sections: dict[str, list[str]]) -> str:
    parts = []
    for name in _ALL_SECTIONS:
        notes = sections.get(name) or []
        if notes:
            parts.append(name + ":\n" + "\n".join("- " + n for n in notes))
    return "\n".join(parts)


def _likeness(a: str, b: str) -> float:
    x, y = set(_norm_note(a).split()), set(_norm_note(b).split())
    return len(x & y) / len(x | y) if x and y else 0.0


def _keep_closed(merged: dict[str, list[str]], prior: dict[str, list[str]]) -> None:
    """A checkpoint stored by an earlier Harbor can hold notes read as Closed
    threads; keep them as Done or decided so the next fold does not drop them."""
    seen = {_norm_note(n) for notes in merged.values() for n in notes}
    for note in prior.get(_CLOSED) or []:
        key = _norm_note(note)
        if key and key not in seen:
            merged[_DEFAULT_SECTION].append(note)
            seen.add(key)


def merge_notes(prior: dict[str, list[str]], delta: str) -> dict[str, list[str]]:
    """`prior` plus the notes in the model's `delta`: new notes appended to their
    sections (never a repeat of a kept note), closed threads taken out of Open
    threads. Nothing already kept is rewritten."""
    merged = {name: list(prior.get(name) or []) for name in _ALL_SECTIONS}
    _keep_closed(merged, prior)
    new = parse_checkpoint(delta, default=_DEFAULT_SECTION)
    for closed in new[_CLOSED]:
        # The thread it copies word for word, else the one it is most like:
        # closing "Book the vet for next week" leaves "Book the dentist for
        # next week" open.
        threads = merged["Open threads"]
        gone = [n for n in threads if _norm_note(n) == _norm_note(closed)]
        if not gone and threads:
            best = max(threads, key=lambda n: _likeness(n, closed))
            gone = [best] if _likeness(best, closed) >= 0.6 else []
        merged["Open threads"] = [n for n in threads if n not in gone]
    seen = {_norm_note(n) for notes in merged.values() for n in notes}
    for name in _ALL_SECTIONS:
        for note in new[name]:
            key = _norm_note(note)
            if key and key not in seen:
                merged[name].append(note)
                seen.add(key)
    return merged


def _key_tokens(text: str) -> list[str]:
    digits = [t.rstrip(".,:;'-") for t in _KEY_DIGITS.findall(text)]
    names = [n for n in _KEY_NAME.findall(text)]
    return [t for t in dict.fromkeys(digits + names) if len(t) >= 2]


# A pure question: one sentence that opens with a question word and ends with
# "?". "My code is 3-9-1-4, can you remember it?" opens with a statement, and
# "Will Ortiz is my landlord" or "Can't make the 14:30" do not end with "?".
_QUESTION = re.compile(r"^(?:what|what's|whats|who|who's|when|where|which|how|why|is|are|can|"
                       r"could|do|does|did|will|would|should)(?![\w'’])(?:[^.!?]|\.(?=\d))*\?$", re.I)
# A polite request that hands over a fact is not a pure question: "Can you remember
# that my code is 3-9-1-4?", "Will you keep in mind my flight is UA 1192?". Only
# "that <subject>" or "that/my ... is/are" after the request counts, so "Can you remember
# the code for gate 4?" or "...what my code was?" stay questions.
_FACT_REQUEST = re.compile(
    r"^(?:can|could|will|would)\s+you\s+(?:please\s+)?(?:remember|note|keep\s+in\s+mind|write\s+down|"
    r"jot\s+down|make\s+a\s+note)\s+(?:that\s+(?:my|our|the|i|we|he|she|it|they|their|his|her)(?![\w])|"
    r"(?:that|my)\s+(?![^?]*\b(?:what|when|where|which|who|whom|whose|why|how|if|whether)\b)[^?]*\b(?:is|are)\b)",
    re.I)


def _carry_forward(merged: dict[str, list[str]], fold_lines: list[str]) -> None:
    """Keep, word for word, each folded user statement whose names or numbers
    the merged notes lost (see the section comment). A question carries no
    fact of the user's ("what's 15% of 84?"), so it is never carried."""
    held = "\n".join(n for notes in merged.values() for n in notes).casefold()
    for line in fold_lines:
        if not line.startswith("- User: "):
            continue
        said = line[len("- User: "):]
        if _QUESTION.search(said.strip()) and not _FACT_REQUEST.search(said.strip()):
            continue
        tokens = _key_tokens(said)
        if tokens and any(t.casefold() not in held for t in tokens):
            note = _clip("User said: " + said, _NOTE_MAX_CHARS)
            merged["Key details"].append(note)
            held += "\n" + note.casefold()


def cap_checkpoint(sections: dict[str, list[str]], limit: int = _SUMMARY_MAX_CHARS) -> str:
    """The rendered checkpoint within `limit`, oldest notes of the least valuable
    sections going first (_EVICT_ORDER)."""
    sections = {name: list(sections.get(name) or []) for name in _ALL_SECTIONS}
    text = render_checkpoint(sections)
    while len(text) > limit:
        victim = next((name for name in _EVICT_ORDER if sections[name]), None)
        if victim is None:
            break
        sections[victim].pop(0)
        text = render_checkpoint(sections)
    return text if len(text) <= limit else _clip(text, limit)


def _fold_input(turns: list[dict], shown: set[int] | None = None) -> tuple[list[str], int]:
    """Fold lines for the oldest of `turns` that fit _FOLD_INPUT_MAX_CHARS,
    and how many turns they cover (always >= 1 when `turns` is non-empty).
    A turn whose idx is not in `shown` (when given) is folded with no line."""
    lines: list[str] = []
    used = 0
    folded = 0
    for turn in turns:
        line = (digest_line(turn["role"], turn["content"], user_chars=_FOLD_USER_CHARS,
                            assistant_chars=_FOLD_ASSISTANT_CHARS)
                if shown is None or turn["idx"] in shown else "")
        if folded and line and used + len(line) + 1 > _FOLD_INPUT_MAX_CHARS:
            break
        folded += 1
        if line:
            lines.append(line)
            used += len(line) + 1
    return lines, folded


def _pressure_fold(pending: list[dict]) -> int:
    """How many of the oldest unsummarized turns to fold because the digest is
    filling up (0 when it is not), ending before a user turn.

    Without this, a chat of long replies could age turns out of the digest
    (cap_digest drops its oldest lines) long before KEEP_MESSAGES made them due
    for the summary: they were in neither, the hole the long-chat measure found
    at 24 to 36 exchanges back."""
    older = pending[:-_LIVE_TAIL] if len(pending) > _LIVE_TAIL else []
    sizes = [len(line) + 1 if (line := digest_line(t["role"], t["content"])) else 0 for t in older]
    total = sum(sizes)
    if total <= _PRESSURE_HIGH * DIGEST_MAX_CHARS:
        return 0
    n = 0
    while n < len(older) and total > _PRESSURE_LOW * DIGEST_MAX_CHARS:
        total -= sizes[n]
        n += 1
    while n < len(older) and older[n]["role"] != "user":
        n += 1
    return n


def _fold_prompt(prior: str, transcript: str) -> str:
    return (
        "Notes already kept about this conversation:\n<notes>\n"
        f"{prior or '(none yet)'}\n</notes>\n\n"
        f"New turns:\n<turns>\n{transcript}\n</turns>\n\n"
        "Write notes ONLY for what the new turns add. Use these headings, and skip "
        "any heading with nothing new:\n"
        "About the user: facts the user stated about themselves, their people, "
        "places and preferences\n"
        "Key details: exact names, numbers, codes, dates, amounts and addresses, "
        "copied character for character\n"
        "Done or decided: what was done, sent, scheduled or chosen\n"
        "Open threads: requests not finished, and questions or offers still "
        "awaiting an answer\n"
        "Closed threads: any open thread from the kept notes that the new turns "
        "finished, copied word for word\n"
        "One short line per note, starting with \"- \". Never repeat a kept note. "
        "If the new turns add nothing worth keeping, write only: - nothing new"
    )


_FOLD_SYSTEM = ("You keep short running notes about a conversation for an assistant. "
                "You write only notes, never a reply to anyone.")


class FoldModelNotResident(RuntimeError):
    """The fold's model isn't in memory, so the fold stands down."""


async def require_resident(client: OMLXClient, model: str) -> None:
    """The fold is background upkeep: resident-only, like every other background call.

    It runs on `model` only if the engine already holds it, and never loads or
    unloads anything. It used `ensure_only(model)`, which on Harbor's engine unloads
    every resident model outside the keep-warm set and then loads `model`: on a
    roster whose turn model differs from the summary model, the fold after each
    turn swapped the turn's model out. Standing down counts as a fold failure, so
    a chat whose summary model is never resident still gets the condensed-notes
    fallback after _MAX_FOLD_FAILURES folds.
    """
    if model not in set(await client.loaded_models()):
        raise FoldModelNotResident(model)


async def maybe_summarize(client: OMLXClient, sid: str, model: str, prepare=None) -> None:
    """Fold turns that fell out of the live window into the rolling checkpoint.

    Calls an optional async ``prepare`` hook only when a fold is actually
    needed. Best-effort: never raises. Input, output and retries are bounded —
    see "THE ROLLING SUMMARY" above.
    """
    from service.inference.remote_policy import cloud_output_budget
    try:
        sess = store.get_session(sid)
        if not sess:
            return
        summarized_idx = sess["summarized_idx"]
        pending = store.turns_from(sid, summarized_idx)
        overflow = len(pending) - KEEP_MESSAGES
        # Fold in BATCHES, not every single turn past the window: a fold is a
        # generation on the engine the user's next turn needs. KEEP_MESSAGES=40
        # leaves ample slack to let a few turns queue up first; digest pressure
        # folds sooner when long replies would otherwise age turns out unseen.
        due = max(overflow if overflow >= _FOLD_BATCH else 0, _pressure_fold(pending))
        if due <= 0:
            return
        # Only turns the user has not had Harbor forget reach the summarizer
        # or are kept word for word. Unknown (the check failed) counts as a
        # fold failure: no model call, and at _MAX_FOLD_FAILURES the turns are
        # folded with no notes, so a broken check cannot stall the summary.
        visible = _visible(sid, pending[:due])
        if visible is None:
            count = _fold_failures[sid] = _fold_failures.get(sid, 0) + 1
            if count >= _MAX_FOLD_FAILURES:
                store.set_summary(sid, sess["summary"] or "", summarized_idx + min(due, _FOLD_BATCH))
            return
        shown = {t["idx"] for t in visible}
        lines, folded = _fold_input(pending[:due], shown)
        end_idx = summarized_idx + folded
        prior = parse_checkpoint(sess["summary"] or "")
        if not lines:
            # Nothing condensable (blank turns): advance without a model call,
            # leaving the stored summary exactly as it was.
            store.set_summary(sid, sess["summary"] or "", end_idx)
            return
        transcript = "\n".join(lines)
        visible = [t for t in visible if t["idx"] < end_idx]
        carry = [line for t in visible
                 if (line := digest_line(t["role"], t["content"], user_chars=_FOLD_USER_CHARS,
                                         assistant_chars=_FOLD_ASSISTANT_CHARS))]
        notes = [line[2:] for t in visible
                 if (line := digest_line(t["role"], t["content"]))]
    except Exception:  # noqa: BLE001 — memory upkeep must never break a chat
        return
    failure = None
    try:
        if prepare is not None:
            await prepare()
        # no_thinking_kwargs: the source text is already in the prompt and
        # nothing is being figured out; on a thinking model the output budget
        # cannot hold a think block AND the notes (a truncated, blank result
        # used to stall the fold forever).
        resp = await client.chat(
            model,
            [{"role": "system", "content": _FOLD_SYSTEM},
             {"role": "user", "content": _fold_prompt(cap_checkpoint(prior), transcript)}],
            max_tokens=cloud_output_budget(_FOLD_OUTPUT_TOKENS),
            **no_thinking_kwargs(model),
        )
        choice = resp["choices"][0]
        delta = (choice["message"].get("content") or "").strip()
        if choice.get("finish_reason") in ("length", "error"):
            failure = f"finish_reason={choice['finish_reason']}"
        elif not delta:
            failure = "empty summary"
    except Exception as exc:  # noqa: BLE001 — memory upkeep must never break a chat
        failure = type(exc).__name__

    try:
        if failure is None:
            _fold_failures.pop(sid, None)
            merged = merge_notes(prior, delta)
            _carry_forward(merged, carry)
            store.set_summary(sid, cap_checkpoint(merged), end_idx)
            return
        count = _fold_failures[sid] = _fold_failures.get(sid, 0) + 1
        if count < _MAX_FOLD_FAILURES:
            return
        merged = {name: list(prior.get(name) or []) for name in _ALL_SECTIONS}
        _keep_closed(merged, prior)
        merged[CONDENSED] += [_clip(n, _NOTE_MAX_CHARS) for n in notes]
        store.set_summary(sid, cap_checkpoint(merged), end_idx)
        if sid not in _fallback_logged:
            _fallback_logged.add(sid)
            log.warning("rolling summary: %d consecutive fold failures (last: %s); "
                        "folding %d turns as condensed notes instead",
                        count, failure, folded)
    except Exception:  # noqa: BLE001 — memory upkeep must never break a chat
        pass

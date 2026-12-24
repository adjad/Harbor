"""The planner's tool menu: retrieval plus each relevant family's core tools.

Replaces the regex router's POSITIVE steering for planner turns — no forced
first tool, no router-direct calls, no narrow subsets that keep one half of a
compound request — while the router's negative contract (forbidden tools,
argument bindings) still applies on top. Measured on the 439-case routing
corpus (2026-10-13, origin/main 8af31bda): the regex router's menus missed a
needed tool in ~9% of cases, fell back to the generic lexical menu in 29%, and
62% of offered tools were not needed (precision 0.38). In a production-loop
mirror on LFM2.5-24B, 11 of 19 failures were the menu, e.g. "do i have anything
on sunday" offered `stopwatch` but not `get_upcoming`, and "let dad know i
landed" offered `forward_email` but not `send_message`.

Menu = lexical retrieval (the existing BM25 ranker) ∪ the core tools of every
family the request touches. A family is touched when a retrieved tool belongs
to it or a broad family hint matches. Hints only ADD tools; they never force,
order or remove one, so a wrong hint costs a few menu slots, not a turn.

Core tools are listed by name. Names that are not registered are skipped, so a
renamed or merged tool simply drops out of its family until this table is
updated — the registry, not this file, decides what exists.
"""
from __future__ import annotations

import re

MAX_MENU = 20
LEXICAL_K = 8
LEXICAL_K_HINTED = 4

CORE: dict[str, tuple[str, ...]] = {
    # Order matters: the head of each touched family (CORE_HEAD, or the
    # family's own HEAD_SIZE) is offered before retrieval and survives the cap.
    "calendar": ("get_upcoming", "find_free_time", "search_reminders", "get_my_day_plan",
                 "get_past_events", "add_reminder", "add_calendar_event",
                 "update_reminder", "complete_reminder",
                 "cancel_event", "update_event", "clear_reminders"),
    "mail": ("view_emails", "summarize_emails", "send_email", "reply_to_email", "draft_email",
             "forward_email", "schedule_send"),
    "messages_contacts": ("lookup_contact", "send_message", "view_messages", "summarize_messages",
                          "draft_message", "search_conversations", "view_chats", "send_chat"),
    "notes": ("search_notes", "create_note", "append_note", "delete_note"),
    "memory": ("remember", "recall", "search_conversations", "forget"),
    "files": ("find_files", "list_dir", "read_file", "move_path"),
    "public_web": ("web_search", "web_fetch", "get_weather", "travel_time", "find_place"),
    "apps_media": ("open_app", "quit_app"),
    "device": ("system_status", "toggle_setting", "clipboard_read"),
    "automation": ("set_timer", "manage_timers", "run_shell"),
    "compute": ("calculate", "convert_units", "world_time"),
    "harbor_activity": ("get_recent_activity",),
}
CORE_HEAD = 4
# Families whose everyday tools do not fit in four. A head of four cut
# update_reminder, complete_reminder, find_free_time and get_past_events from
# every calendar menu that retrieval filled, and draft_email/forward_email
# from mail. Destructive and bulk tools stay in the tail.
HEAD_SIZE: dict[str, int] = {"calendar": 9, "mail": 6}


def head_size(family: str) -> int:
    return HEAD_SIZE.get(family, CORE_HEAD)

_DAYS = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?s?"
HINTS: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = tuple(
    (re.compile(p, re.I), fams) for p, fams in (
        (rf"\b(?:{_DAYS}|today|tonight|tomorrow|tmrw|this (?:week|weekend|morning|afternoon|evening)|"
         r"next (?:week|month)|calendar|schedule|agenda|meeting|appointment|event|busy|free\b|"
         r"plans?|to-?do|todo|task|due|deadline|remind|reminder|ping me|nudge me|at \d{1,2}(?::\d\d)?\s*(?:am|pm)?)\b",
         ("calendar",)),
        (r"\b(?:e-?mail\w*|emials?|emals?|inbox|g?mail|repl(?:y|ied)|respond|forward|newsletter|unsubscribe)\b",
         ("mail",)),
        (r"\b(?:texts?|txts?|messages?|imessages?|sms|tell\s+(?!me\b)\w+|let\s+(?!me\b)\S+(?:\s+\S+)?\s+know|"
         r"ping\s+(?!me\b)\w+|contact|phone|call\s+(?!me\b)\w+|what did \w+ (?:say|send)|wish \w+|"
         r"(?:get back|write) to \w+)\b", ("messages_contacts",)),
        (r"\b(?:notes?|wrote down|jotted|code|password|combo|combination|membership|member id|"
         r"account number|frequent flyer|locker|parked|where did i put|name of)\b", ("notes", "memory")),
        (r"\b(?:remember|remeber|forget|stop remembering|memor(?:y|ies)|what you know|keep in mind|fyi|did i mention|did we talk|talk(?:ed)? about|"
         r"you recommended|i said|you know about me|my preferences?)\b", ("memory",)),
        (r"\b(?:file|files|folder|downloads|desktop|documents|pdf|docx?|resume|cv|photos?)\b", ("files",)),
        (r"\b(?:weather|forecast|rain|news|look up|search the web|google|price|stock|hours|"
         r"open(?:s|ing)? (?:at|time)|directions|drive|traffic|how far|near(?:by| me)|restaurant|"
         r"who is|ceo|right now|latest|define|definition|meaning of|what does \S+ mean)\b", ("public_web",)),
        (r"\b(?:open|launch|quit|close)\b", ("apps_media",)),
        (r"\b(?:wi-?fi|bluetooth|battery|"
         r"brightness|dark mode|settings?)\b", ("device",)),
        (r"\b(?:timer|alarm|stopwatch|countdown|shortcut)\b", ("automation",)),
        (r"\b(?:what'?s new|anything new|what did i miss|anything i missed|catch me up|"
         r"while i was (?:out|away|gone))\b", ("harbor_activity",)),
        (r"\b(?:calculate|convert|what time is it in|percent|\d+\s*[x*/+-]\s*\d+)\b", ("compute",)),
        # Connected chat apps (view_chats/send_chat, offered only while connected).
        (r"\b(?:whats\s?app|slack|discord)\b", ("messages_contacts",)),
    ))


# `forget` is offered only for a message that OPENS with an instruction to
# forget: "forget my gate code", "please stop remembering ...", "delete what you
# know about my ex". Questions ("did you forget ...?"), statements ("I forget
# my gate code") and negations ("don't forget ...") never open that way.
# Three independent review rounds on #211 each found phrasings that slipped
# past "forget appears anywhere, minus negations".
_FORGET_INTENT_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?harbor[,:]?\s+)?(?:(?:please|pls|just|can\s+you|could\s+you|would\s+you|"
    r"will\s+you|i\s+want\s+you\s+to|i\s+need\s+you\s+to)\s+)*"
    r"(?:forget|stop\s+remembering|unlearn|"
    # A generic deletion verb counts only with memory as its DIRECT object,
    # or "X from your memory" inside one clause with no but/keep/not:
    # "delete my notes, but keep your memory of my gate code" must not match
    # (fourth independent review of #211).
    r"(?:delete|remove|erase|wipe|clear)\s+(?:all\s+)?(?:of\s+)?(?:your\s+|the\s+|my\s+)?"
    r"(?:memor(?:y|ies)(?!\s+(?:card|stick|usage|pressure|leaks?|chips?|slots?))|"
    r"what\s+you\s+(?:know|remember))|"
    r"(?:delete|remove|erase|wipe|clear)\s+(?:(?!but\b|keep\b|not\b|and\b)[^\s,.;:?!]+\s+){0,6}"
    r"from\s+(?:your\s+)?memory)\b", re.I)
# ...but not when that first clause is about forgetting some other time or how it works:
# "can you forget my birthday later if I want". Asked of the first clause only, so
# "forget my gate code, I'll give you the new one later" still counts.
_FORGET_SOMEDAY_RE = re.compile(
    r"\b(?:later|someday|some\s+day|one\s+day|eventually|in\s+the\s+future|ever|"
    r"if\s+i\s+(?:\w+\s+){0,2}(?:want|wanted|ask|asked|need|needed|say|said)|"
    r"would\s+(?:that|it|you)|is\s+it\s+(?:stuck|permanent|forever)|or\s+(?:is|will|would|can|do)|"
    r"how\s+(?:do|would|can|could|does))\b", re.I)
_FIRST_CLAUSE_RE = re.compile(r"[^.!?\n,;]*")
# The instruction words in front of what is to be forgotten.
_FORGET_LEAD_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?harbor[,:]?\s+)?(?:(?:please|pls|just|can\s+you|could\s+you|would\s+you|"
    r"will\s+you|i\s+want\s+you\s+to|i\s+need\s+you\s+to)\s+)*"
    r"(?:forget|stop\s+remembering|unlearn|delete|remove|erase|wipe|clear)\b\s*"
    r"(?:(?:all\s+)?(?:of\s+)?(?:your\s+|the\s+|my\s+)?(?:memor(?:y|ies)|what\s+you\s+(?:know|remember))"
    r"\s*(?:of|about|on)?\b\s*)?", re.I)
_FROM_MEMORY_RE = re.compile(r"\s*\bfrom\s+(?:your\s+)?memory\s*$", re.I)
# "forget it", "forget about that", "forget I asked", "forget what I just said": never mind, not a
# fact to remove.
_DISMISSAL_RE = re.compile(
    r"(?:about\s+)?(?:it|that|this|them|all\s+that|"
    r"(?:that\s+|what\s+|everything\s+)?i\s+(?:just\s+)?(?:said|asked(?:\s+for)?|told\s+you|mentioned|wrote))?",
    re.I)
# A second clause that asks for something else: "forget the email, just tell me my schedule".
_NEXT_REQUEST_RE = re.compile(
    r"\s*(?:(?:just|instead|now|rather|and|but|so|then|please|ok(?:ay)?)\s+)*"
    r"(?:remind|set|tell|show|what|what['’]?s|whats|when|where|who|how|is|are|can|could|will|would|do|does|"
    r"check|read|send|text|email|call|add|create|find|open|play|schedule|book|make|give|list|search|"
    r"look|get|start|turn|move|reply|write|draft)\b", re.I)
# Harbor's own offer to forget, as the whole last sentence of its reply.
_FORGET_OFFER_RE = re.compile(
    r"(?:shall\s+i|should\s+i|do\s+you\s+want\s+me\s+to|would\s+you\s+like\s+me\s+to|want\s+me\s+to)\s+"
    r"(?:forget\s+(?P<forget>[^?\n]{1,160}?)|(?:delete|remove|erase)\s+(?P<delete>[^?\n]{1,120}?)\s+"
    r"from\s+(?:my\s+)?memory)\s*\?", re.I)
_ASSENT_RE = re.compile(r"\s*(?:yes|yeah|yep|yup|sure|ok(?:ay)?|please(?:\s+do)?|do\s+it|go\s+ahead)"
                        r"(?:[\s,]+(?:please|thanks|thank\s+you|do\s+it|go\s+ahead))*\s*[.!]*\s*", re.I)
_SENTENCE_END_RE = re.compile(r"(?<=[.!?])\s+|\n+")
# Words that don't name the fact itself: "my OLD gate code", "your gate code INSTEAD". Never a
# pronoun: "her phone number" must not become every phone number. Dropped from both what was asked and the query, on top of the
# memory store's own stop words (service/memory/facts.terms), which forget itself matches with.
# Nor are the courtesies around a request ("forget my birthday pls"), which no fact is named by.
FORGET_FILLER = frozenset("old former previous current instead memory memories just "
                          "pls plz please thanks thank thx kindly".split())
# Harbor's own things, not memories: "forget the reminder, I'll do it myself", "forget about the email".
_OWN_THINGS = frozenset("email emails mail mails reminder reminders timer timers alarm alarms draft drafts "
                        "message messages text texts event events meeting meetings task tasks call calls "
                        "search request question order list it that this".split())
_MEMORY_WORD_RE = re.compile(r"\b(?:memor(?:y|ies)|remember\w*)\b", re.I)

# What the model is told when it reaches for forget without the rule: true for typos, other
# languages and questions too.
FORGET_NOT_ASKED = ("the user's message does not ask Harbor to forget something. Harbor forgets only when "
                    "the person's own message starts with an English instruction such as \"forget my gate "
                    "code\" (not a question, not \"forget it\" or \"forget what I said\"), or is a yes to "
                    "Harbor's own question \"Shall I forget …?\"")


def forget_request(text: str, reply_before: str = "") -> str | None:
    """What the person asked Harbor to forget in THIS message, or None if they did not ask.

    The one rule behind every way `forget` is offered or run (the planner menu below,
    service/agent/loop.py for every other turn, and service/safety/intent_guard.py at the call).
    Only the person's own message counts, with quoted words masked; never an email, a page or a
    tool result. It counts when:
    - the message starts with an instruction to forget (_FORGET_INTENT_RE), is not a question
      (no "?" anywhere), its first clause is not about some other time, what follows the verb is
      not a dismissal ("forget it", "forget what I said"), and the next clause asks for nothing
      else. The answer is what follows the instruction in that first clause.
    - or the message is a bare yes and `reply_before`, Harbor's reply right before it, ends with
      its own offer to forget as a whole sentence with no "or" in it. The answer is that offer's
      object.
    A forget that runs without a card relies on this."""
    from service.utterance_shape import mask_quoted
    said = mask_quoted(text or "").strip()
    if _FORGET_INTENT_RE.search(said):
        if "?" in said:
            return None
        first = _FIRST_CLAUSE_RE.match(said).group(0)
        if _FORGET_SOMEDAY_RE.search(first):
            return None
        rest = said[len(first):].lstrip(".!,;\n ")
        if rest and _NEXT_REQUEST_RE.match(rest):
            return None
        obj = _FROM_MEMORY_RE.sub("", _FORGET_LEAD_RE.sub("", first, count=1)).strip()
        if not obj or _DISMISSAL_RE.fullmatch(obj):
            return None
        obj = _unmask(obj, text or "")
        named = forget_words(obj)
        if named and named <= _OWN_THINGS and not _MEMORY_WORD_RE.search(said):
            return None
        return obj
    if reply_before and _ASSENT_RE.fullmatch(said):
        last = _SENTENCE_END_RE.split(mask_quoted(reply_before).strip())[-1].strip()
        offer = _FORGET_OFFER_RE.fullmatch(last)
        # "…your gate code and your birthday?" names two things: a yes cannot say which.
        if offer and not re.search(r"\b(?:or|and)\b", last, re.I):
            return _unmask((offer.group("forget") or offer.group("delete")).strip(), reply_before, last=True)
    return None


# "Which one?" after forget listed several memories: "the gate code one", "Ana's".
_PICK_EXTRA = frozenset("one ones mean yes ok okay sure the".split())


def forget_pick(text: str, listed: list[dict] | None) -> dict | None:
    """The one memory the person names from the list forget itself returned last turn
    (service/memory/subject.awaiting_forget), or None. Never from words in Harbor's reply, an
    agenda or an email: only that list's own ids. Every content word they use must be in
    exactly one listed memory, and a question picks nothing."""
    from service.utterance_shape import mask_quoted
    said = mask_quoted(text or "")
    if not listed or "?" in said or _FORGET_INTENT_RE.search(said):
        return None
    named = forget_words(said) - _PICK_EXTRA
    hits = [item for item in listed if named and named <= forget_words(item["text"])]
    return hits[0] if len(hits) == 1 else None


def _unmask(obj: str, original: str, *, last: bool = False) -> str:
    """Put the person's (or Harbor's offer's) quoted words back into the object, so "forget the
    note "call me later"" names that note and not every note. `last`: the object is in the last
    sentence of `original`, not the first clause."""
    from service.utterance_shape import mask_quoted, quoted_spans
    if '"…"' not in obj:
        return obj
    masked = mask_quoted(original)
    at = masked.rfind(obj) if last else masked.find(obj)
    quotes = [original[a:b] for a, b in quoted_spans(original)][masked[:max(at, 0)].count('"…"'):]
    parts = obj.split('"…"')
    return parts[0] + "".join(q + rest for q, rest in zip(quotes, parts[1:]))


def forget_words(text: str) -> frozenset[str]:
    """The words that name the fact: the memory store's own terms, without FORGET_FILLER."""
    from service.memory.facts import terms
    return frozenset(t for t in terms(text or "") if t not in FORGET_FILLER)


def forget_query_problem(query: str, named: str, memories=None) -> str | None:
    """Why `forget(query)` is not what the person asked for, or None. The query must name every
    word of the fact that was asked (one part of "X and Y" at a time): "gate code" for "forget my
    old gate code", but never "dentist" alone for "forget that my dentist is on Friday", since
    forget removes every memory that has all of the query's words.

    A query may also carry words of the stored fact itself ("my birthday is June 9" for "forget my
    birthday"), but only when `memories` (words -> the texts of the active memories that have every
    one of them) shows that exactly one memory has every word that was asked, and that this same
    memory has every word of the query. Then the extra words cannot change what is forgotten. A
    word in no memory, or several memories with the asked words, still refuses."""
    asked = forget_words(query)
    if not asked:
        return "its query names no fact"
    parts = [forget_words(p) for p in re.split(r"\s*,\s*|\s+and\s+", named)]
    if any(part and asked == part for part in parts):
        return None
    wider = [part for part in parts if part and part < asked]
    if wider and memories is not None:
        from service.memory.facts import names_all_terms
        for part in wider:
            having = memories(part)
            if len(having) == 1 and names_all_terms(" ".join(sorted(asked)), having[0]):
                return None
        return "its query has words beyond what the user asked to forget, and they do not pick out one memory"
    return "its query does not name exactly what the user asked to forget"


def asks_to_forget(text: str, reply_before: str = "") -> bool:
    """Whether `forget` may be offered or run for this message (see forget_request)."""
    return forget_request(text, reply_before) is not None


def family_of(name: str) -> str:
    from service.router.model_led import family_for, registry_specs
    from service.tools.registry import REGISTRY
    tool = REGISTRY.get(name)
    return family_for(registry_specs({name: tool})[0]) if tool is not None else "other"


def hinted_families(text: str) -> list[str]:
    seen: list[str] = []
    for pattern, fams in HINTS:
        if pattern.search(text or ""):
            seen.extend(f for f in fams if f not in seen)
    return seen


def _admissible(name: str, text: str, *, context_open: bool, hinted: bool = False,
                last_assistant: str = "") -> bool:
    """Registered, routable and available, and through the same write/outbound
    gates the retrievers already apply (sends are offered only when the words
    can ask for one; file deletion only with file-action words).

    `hinted`: the tool's family was named by the request. That opens the
    FILE-mutation gate for non-file families — `remember` is registered as
    fs_write, so the file gate otherwise hides it from "remember that my
    wife's birthday is March 3". Delete-category tools (`forget`) are offered
    only when the request itself has deletion words, and the outbound and
    bulk-delete intent gates are never opened by a hint."""
    from service.tools.registry import REGISTRY, is_tool_routable
    from service.router.semantic import gated_tool_allowed, _allowed, _gate_open, _DELETE_INTENT_RE
    from service.router.turn_guards import has_write_intent
    tool = REGISTRY.get(name)
    if tool is None or tool.unavailable_reason or not is_tool_routable(name):
        return False
    if name == "forget":
        # `forget` deletes memories and their correction history at once, so
        # it needs an affirmative, un-negated request to forget something in
        # THIS message; neither a family hint nor the previous turn opens it.
        # Independent review of #211: "what is my gate code", "do not forget
        # my gate code" and "delete the old file and recall my gate code" had
        # all put it on the menu.
        if not asks_to_forget(text, last_assistant):
            return False
    elif tool.category.endswith("_delete") and not (context_open or _DELETE_INTENT_RE.search(text)):
        return False
    open_gate = (_gate_open(text, writing=has_write_intent(text)) or context_open
                 # `remember` is registered as fs_write, so a memory hint opens
                 # the gate for `remember` alone — never for other write tools.
                 # `forget` has its own stricter `asks_to_forget` gate above.
                 or (hinted and name == "remember")
                 or name == "forget")
    return _allowed(name, writing=open_gate) and gated_tool_allowed(name, text, context_open=context_open)


def build_menu(text: str, *, last_assistant: str | None = None,
               forbidden: frozenset[str] = frozenset(), context_open: bool = False,
               max_tools: int = MAX_MENU) -> list[str]:
    """Tool names to offer a planner turn, most relevant first.

    A short follow-up ("yes please", "tell her i'll be there") borrows family
    hints from the previous assistant turn, which is where its subject lives.
    The previous turn opens the outbound/delete gates only when it offered such
    an action, mirroring the retrievers' `context_open`.
    """
    from service.router.reranker import ranked_lexical_candidates
    from service.router.turn_guards import has_write_intent
    from service.utterance_shape import mask_quoted

    masked = mask_quoted(text or "")
    followup = bool(last_assistant) and len(masked.split()) <= 6
    if followup and not context_open:
        from service.router.semantic import outbound_intent
        context_open = outbound_intent(last_assistant or "") or bool(
            re.search(r"\b(?:send|reply|delete|clear|cancel|remove)\b", last_assistant or "", re.I))
    ranked = ranked_lexical_candidates(masked, writing=has_write_intent(masked), k=LEXICAL_K,
                                       context_open=context_open)
    families = hinted_families(masked)
    if followup:
        families += [f for f in hinted_families(last_assistant or "") if f not in families]
    if not {"messages_contacts", "mail"} & set(families):
        # Addressed to someone but naming no channel: "holler at Sam", "ask
        # Sam if he's free", "give dad a ring". The outbound gate already
        # opened for these; what was missing was the family, so the menu
        # carried no messaging tool at all (12 of the 16 corpus misses).
        from service.router.semantic import outbound_intent
        if outbound_intent(masked):
            families.append("messages_contacts")
    if families:
        # The request named its domains: retrieval keeps its top two (typos
        # and synonyms the hints miss: "chek my texts", "wether") plus a few
        # tools from those families, but imports no whole family. Measured on "whats on my todo list": the lexical
        # top-3 pulled in the automation and device families, and the menu
        # carried list_shortcuts, harbor_mcp and set_display next to the
        # calendar tools; the model then planned cannot_do.
        ranked = list(dict.fromkeys(ranked[:2] + [n for n in ranked if family_of(n) in families][:LEXICAL_K_HINTED]))
    else:
        for name in ranked[:2]:
            fam = family_of(name)
            if fam in CORE and fam not in families:
                families.append(fam)

    menu: list[str] = []

    hinted = set(hinted_families(masked))

    def add(name: str, fam: str | None = None) -> None:
        if (name not in menu and name not in forbidden
                and _admissible(name, masked, context_open=context_open, hinted=fam in hinted,
                            last_assistant=last_assistant or "")):
            menu.append(name)

    # The shared named-time grammar supplies a missing capability hint, not
    # execution authority. Keep availability, source exclusions and the cap.
    from service.calendar_time_intent import named_calendar_time
    named = named_calendar_time(text)
    if named is not None and named.supported:
        if named.personal and not named.no_calendar:
            add('get_upcoming', 'calendar')
        elif not named.personal and named.public_provenance and not named.no_web:
            add('web_search', 'public_web')

    # Interleave so every touched family keeps its first core tools even when
    # the cap bites: core heads first, round-robin across families (so a long
    # calendar head cannot crowd out the next family), then retrieval, then
    # the rest of cores.
    heads = {fam: CORE.get(fam, ())[:head_size(fam)] for fam in families}
    for i in range(max((len(h) for h in heads.values()), default=0)):
        for fam in families:
            if i < len(heads[fam]):
                add(heads[fam][i], fam)
    for name in ranked:
        add(name)
    for fam in families:
        for name in CORE.get(fam, ())[head_size(fam):]:
            add(name, fam)
    return menu[:max_tools]


# ACT BEFORE ANSWERING. Families whose answer lives in the user's own data:
# a request that names one AND talks about the user ("my", "I", "am I") has
# to be looked up, never answered from the model's head or bounced back as a
# clarifying question before anything was checked. Public lookups need no
# first-person reference: "define ephemeral", "who is the ceo of X".
_PERSONAL_FAMILIES = frozenset({"calendar", "mail", "messages_contacts", "notes", "memory", "files"})
_FIRST_PERSON_RE = re.compile(r"\b(?:my|me|mine|i|i'?m|i've|am\s+i)\b", re.I)
# A writing request is answered with the writing itself. Measured 2026-10-14,
# Ling V3, all 55 chat/clarify corpus cases: the only forced lookups were
# writing requests ("write a regex ...", "draft a speech for my dad's
# retirement", "how should i word a message asking for a raise"). The corpus
# writing requests that ARE actions ("draft an email to Sam") need a write
# tool, which this gate never forces anyway.
_WRITING_RE = re.compile(
    r"^\s*(?:(?:please|pls|can\s+you|could\s+you|would\s+you|help\s+me|i\s+need\s+you\s+to|"
    r"i\s+want\s+you\s+to)\s+)*(?:write|draft|compose|rewrite|reword|rephrase|translate|explain|"
    r"give\s+me\s+(?:a|an|some)\s+(?:\w+\s+)?(?:ways?|versions?|examples?)\b|"
    r"how\s+(?:should|do|can|would)\s+i\s+(?:word|phrase|say)|make\s+this)\b", re.I)


def act_first_tools(text: str, menu: list[str], *, routed=()) -> frozenset[str]:
    """Menu tools a planner turn must try before it answers or clarifies with
    no call at all (service/agent/loop.py, "ANSWERED BEFORE LOOKING").

    Measured 2026-10-14, Ling V3, real planner path: 7 of the 17 failures in
    59 cases planned no call at all, with the menu holding the right tool.
    "what am i forgetting to do this week" was answered with an invented
    meeting; "remember that my wife's birthday is march 3" answered "Your
    wife's birthday is March 3." and saved nothing; "find my resume and email
    it to dana@example.com" asked what the email should say.

    Evidence is the rules router's confident tool subset (`routed`, empty for
    its "ambiguous, model decides" default) plus the menu's own family hints.
    Only READ tools are returned: a forced re-plan never carries a write.
    Three independent review rounds of #221 broke every write exception
    (a question-shape test, then remember's own save guard): "should I turn
    wi-fi off?" forced toggle_setting, and "can you remember that my dog is
    named Max? Please don't save anything" saved it. A turn that genuinely
    asked for a write plans it after the forced lookup, unforced.
    Prohibitions and mentions ("don't search the web, just tell me ...") and
    writing requests never qualify.
    """
    from service.router.model_led import READ_CATEGORIES
    from service.tools.registry import REGISTRY
    from service.utterance_shape import deliberate, mask_quoted

    masked = mask_quoted(text or "")
    if deliberate(text or "") or _WRITING_RE.search(masked):
        return frozenset()
    offered = set(menu)
    pool = set(routed) & offered
    families = set(hinted_families(masked))
    wanted = families & {"public_web"}
    if _FIRST_PERSON_RE.search(masked):
        wanted |= families & _PERSONAL_FAMILIES
    if wanted:
        pool |= {n for n in menu if family_of(n) in wanted}
    return frozenset(n for n in pool if (t := REGISTRY.get(n)) is not None
                     and t.category in READ_CATEGORIES)

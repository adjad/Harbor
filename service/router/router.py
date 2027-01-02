"""Harbor's router — decides which expert handles a request.

Layered for speed: cheap keyword rules catch the obvious cases instantly; an LLM
fallback (the fast model) resolves the ambiguous ones. Output is a role + flags.

Because only some models can drive tools, the router also decides `needs_tools`:
when true the request goes through the agent loop on the tool-capable `agent`
model; otherwise it's a plain completion from the chosen specialist.
"""
from __future__ import annotations

import difflib
import json
import re
from dataclasses import dataclass, field, replace

from service.authored_message import authored_message_intent
from service.utterance_shape import (
    is_mention, is_prohibition, mask_quoted, explanation_remainder,
    quoted_spans, explanation_terms, is_retrospective_communication_question,
    retrospective_communication_roles,
)
from service.config import (
    models_config,
    role_to_model,
    is_tool_capable,
)
from service.inference.omlx_client import OMLXClient
from service.reminder_intent import REMIND_QUESTION_TAIL
from service.router.web_request import (
    Provenance as _WebProvenance,
    WebRequest as _WebRequest,
    PERSONAL_ACCOUNT_PATTERN,
    PERSONAL_CALENDAR_READ_PATTERN,
    WEATHER_CONDITION_PATTERN as _WEATHER_CONDITION,
    _acknowledgement as _web_acknowledgement,
    _pending_offer as _web_pending_offer,
    classify as _classify_web_request,
    own_agenda_question as _own_agenda_question,
)

from service.router.turn_guards import (  # noqa: F401  moved in 5C.1, re-exported
    ACTION_VERB_RE,
    CODE_AUTHOR_RE,
    CODE_RE,
    EMAIL_RE,
    RouteDecision,
    SCHEDULE_RE,
    SEND_EMAIL_RE,
    SEND_MESSAGE_RE,
    STRONG_ACTION_RE,
    _ABSENCE_QUESTION_RE,
    _AFTER_BODY_ACTION_RE,
    _ALL_MUTATING_TOOLS,
    _ALL_SOURCES,
    _AND_NOTIFY_EMAIL_RE,
    _AND_NOTIFY_RE,
    _AND_NOTIFY_TEXT_RE,
    _AVAILABILITY_RE,
    _BEHAVIOR_COMPOUND_RE,
    _BEHAVIOR_CORRECT_GUIDANCE,
    _BEHAVIOR_CORRECT_RE,
    _BEHAVIOR_DAY,
    _BEHAVIOR_DESCRIBE_RE,
    _BEHAVIOR_GUIDANCE,
    _BEHAVIOR_LEAD,
    _BEHAVIOR_PREDICT_RE,
    _BEHAVIOR_TAIL,
    _BEHAVIOR_TOOLS_ALL,
    _BEHAVIOR_USUAL_RE,
    _BODY_OPENING_NO_SEND_RE,
    _CALENDAR_NOUN_RE,
    _CALENDAR_PAST_RE,
    _CALENDAR_PAYLOAD_RE,
    _CALENDAR_READ_RE,
    _CALENDAR_ROUTE_TOOLS,
    _CALENDAR_SURFACE_RE,
    _CALENDAR_WRITE_RE,
    _CAL_WHEN,
    _CHANNEL_OUTBOUND_TOOLS,
    _CLAUSE_ACTION_RE,
    _CLAUSE_SEPARATOR_RE,
    _COMPLETE_RE,
    _COMPOSE_HEAD_RE,
    _COMPOSE_RE,
    _CONDITIONAL_RE,
    _CONTACT_LOOKUP_RE,
    _CONTACT_TOOLS,
    _CORE_SOURCES,
    _Claim,
    _DEVICE_REQUESTS,
    _DEVICE_REQUEST_PREFIX,
    _DEVICE_WRITE_RE,
    _DOCUMENT_RE,
    _DOMAIN_WRITE_TOOLS,
    _DRAFT_INTENT_RE,
    _DRAFT_ONLY_RE,
    _DRAFT_TOOLS,
    _EMAIL_ACTION_RE,
    _EMAIL_ADDRESS_RE,
    _EMAIL_OUTBOUND_WRITE,
    _HISTORY_READ_TOOLS,
    _INBOUND_RE,
    _INBOX_READ_TOOLS,
    _JOIN_CALL_RE,
    _LATER_RE,
    _MESSAGES_INTENT_RE,
    _MESSAGE_LEAD_RE,
    _MESSAGE_NONSMS_RE,
    _NAMED_SINGLE_MESSAGE_RE,
    _NEGATED_STATE_FILTER_RE,
    _NEGATED_WRITE_TAIL_RE,
    _NOTES_INTENT_RE,
    _NOTE_WRITE_RE,
    _NOTIFY_TARGET,
    _NO_SEND,
    _NO_WEB_POLICY_CLAUSE_RE,
    _NO_WEB_POLICY_TEXT,
    _OPEN_ITEM_READ_RE,
    _OUTBOUND_NOTE,
    _OUTBOUND_NOTE_RE,
    _PAYLOAD_TOOLS,
    _PERSON_SAID_RE,
    _PLAIN_TEXT_FILE_RE,
    _PLANNING_RE,
    _PREPARE_ASK,
    _PREPARE_VERB,
    _PRIVATE_POLICY_START,
    _PRIVATE_SOURCE_ACTION,
    _PRIVATE_SOURCE_DENIAL_CLAUSE_RE,
    _PRIVATE_SOURCE_DENIAL_TEXT,
    _PRIVATE_SOURCE_NAME,
    _REMINDER_ROUTE_TOOLS,
    _REMINDER_SURFACE_RE,
    _REMINDER_TASK_CHANNEL_ONLY_RE,
    _REPLY_BODY_RE,
    _REPLY_INTENT_RE,
    _ROUTING_QUOTED_SPAN_RE,
    _SCHEDULED_QUERY_RE,
    _SCHEDULED_SEND_TOOLS,
    _SCHEDULE_ACTION_RE,
    _SCHOOL_CLASS_RE,
    _SELF_SEND_CLAUSE_RE,
    _SELF_SEND_RE,
    _SEND_TOOLS,
    _SENT_ITEM,
    _STOCK_PAYLOAD_RE,
    _STOCK_PAYLOAD_SUBJECT,
    _TELL_BODY_RE,
    _TELL_RECIPIENT,
    _TEXT_NONSMS_RE,
    _TODO_LIST_CREATE_RE,
    _TODO_NOTES_DESTINATION_RE,
    _TODO_RE,
    _TOMORROW_WORD,
    _TOOL_REJECTION_RE,
    _TOPIC_LOOKUP_RE,
    _TYPO_ALIASES,
    _TYPO_CUTOFF,
    _TYPO_KEYWORDS,
    _TopicalMailContract,
    _UNLISTED_WRITE_VERB_RE,
    _WEATHER_PAYLOAD_RE,
    _WHEN_RE,
    _WORD_RE,
    _WRITE_INTENT_RE,
    _behavior_request,
    _calendar_is_excluded,
    _clause_is_excluded,
    _device_request_clauses,
    _dictated_send_guard_text,
    _domain_clause_state,
    _domain_subset,
    _domain_writes,
    _explanation_clause_contract,
    _history_read_contract,
    _inherited_history_reads,
    _knowledge_request,
    _matched_device_tools,
    _merge_claims,
    _mk,
    _mk_direct,
    _mk_scoped,
    _normalize_source_apostrophes,
    _normalize_typos,
    _notes_reminder_read_sources,
    _notes_todo_destination_is_excluded,
    _only_negated_write_intent,
    _outbound_channel,
    _picked_chat_people,
    _positive_clause_remainder,
    _positive_write_intent,
    _private_read_policy,
    _reminder_is_excluded,
    _route_clauses,
    _routing_quote_mask,
    _said_by_known_person,
    _scheduled_send_review,
    _self_send_instruction,
    _stock_payload_identifiers,
    _stock_payload_matches,
    _stock_payload_source_plan,
    _stock_payload_sources,
    _with_chat_history_read,
    _without_message_body,
    behavior_route_claim,
    calendar_is_excluded,
    has_write_intent,
    routing_guard_contract,
)


# `logs` and the plural `folders`/`directories` are here because a filesystem
# chore phrased with them ("move my debug logs into folders by date") matched no
# system noun at all and fell out of the tool routes entirely. Plural `logs`
# only — bare "log" is a verb far more often than a file ("log in", "log my
# workout"), and this set is what decides whether a request gets tools.
SYSTEM_NOUN_RE = re.compile(
    r"\blogs\b|\blog\s?files?\b|"
    r"\b(file|files|folder|folders|directory|directories|dir|desktop|download|downloads|document|"
    r"documents|screen|screenshots?|apps?|applications?|windows?|tabs?|browser|safari|"
    r"chrome|finder|terminal|spotlight|cal[ae]ndars?|schedules?|events?|meetings?|"
    r"email|e-?mail|inbox|mail|messages?|imessages?|texts?|reminders?|note|"
    r"notes|music|songs?|tracks?|playlists?|spotify|volume|brightness|wi-?fi|"
    r"bluetooth|trash|pdf|photos?|images?|disk|battery|readme|config|"
    r"timer|alarm|"
    r"canvas|assignment|assignments|homework|deadline|class|quiz|exam|"
    r"the (?:script|program|code|repo|repository|project)|my (?:mac|computer|files?))\b|"
    r"(?:^|\s)~?[/\\][\w.\-/\\]+|\.\w{1,5}\b", re.I)


# Explicit long-term memory intent -> the remember/recall/forget tools
# (service/tools/memory_tools.py). Narrow on purpose: only phrasings that are
# unambiguously ABOUT the memory itself. Bare "remember" is excluded because
# "remember when we..." and "do you remember the file we edited" are ordinary
# conversation about the current session, not a request to persist anything —
# matching those would write junk facts on every nostalgic phrasing.
MEMORY_SAVE_RE = re.compile(
    # "…that/this/I/my", but NOT "remember TO <verb>" — "remember to buy milk"
    # and "don't forget to call Mom" are reminders, not durable facts, and
    # belong on the calendar route (SCHEDULE_RE picks them up instead).
    r"\b(?:remember|keep in mind|make a note|note) (?:that|this|i|my)\b|"
    r"\bdon'?t forget (?:that|this|i|my)\b|"
    r"\bfrom now on\b", re.I)

MEMORY_QUERY_RE = re.compile(
    r"\b(?:what|anything) do you remember\b|"
    r"\bwhat have you remembered\b|"
    # "what did I tell you about the car" / "did I ever tell you about X" /
    # "what have I told you about Y" — the plainest way anyone asks Harbor to
    # look something up in what they have already told it, and until this
    # branch existed NONE of those phrasings could reach `recall` at all.
    # Verified 2026-08-19: "what did I tell you about the car" matched
    # _COMPOSE_RE's "tell <recipient> about" branch — the recipient being
    # "you", i.e. Harbor itself, now excluded there — and was handed the
    # messages+email read+write subset, with `recall` not in it.
    #
    # Anchored to the assistant as the LISTENER (tell/told/say YOU). That is
    # what makes it a question about the fact store rather than about a
    # conversation with a person: "what did I tell Dan about the car" is a
    # messages question and must not match. "tell you TO <verb>" is excluded
    # for the same reason MEMORY_SAVE_RE excludes "remember to" — a past
    # instruction is not a stored fact.
    r"\bwhat did i (?:tell|say to) you\b(?!\s+to\s+\w)|"
    r"\bwhat did i say about\b|"
    r"\bwhat have i (?:told|said to) you\b|"
    r"\b(?:did|have) i (?:ever\s+)?(?:tell|told) you\s+about\b|"
    r"\b(?:show|list) (?:me )?(?:your |my |everything in )?memor(?:y|ies)\b", re.I)

MEMORY_FORGET_RE = re.compile(
    r"\bforget (?:that|what i|about)\b|\bstop remembering\b", re.I)

_MEMORY_TOOLS = ["remember", "recall", "forget"]

# "What do you know about me/my X", "tell me about myself" -> the same idea
# as MEMORY_QUERY_RE ("what do you remember about X") but broader phrasing,
# so it gets its own narrow subset instead of forcing the ambiguous default.
# Checked AFTER _domain_subset (see route()), so a prompt that also names a
# concrete domain — "what do you know about my calendar" — already matched a
# CALENDAR_NOUN_RE/etc. light-read subset upstream and never reaches this
# rule at all.
#
# Exists because, before this rule, a request like this fell all the way
# through to the generic "ambiguous -> the agent model decides" default with the
# ENTIRE toolset offered — dozens of schemas at once. Verified live on
# LFM2.5-2.6B (now the pinned agent/general model): "What do you know about
# my finances?" got a tool called with {'query': 'investment', 'count': 10}
# (search_notes/recall's shape, borrowed from a neighboring tool under a big
# menu of similarly-themed ones) and summarize_emails called with 'days'
# instead of 'day'. Narrowing to just `recall` removes that ambiguity instead
# of only telling the model harder not to make it.
SELF_QUERY_RE = re.compile(
    r"\bwhat (?:do|did) you (?:know|remember) about (?:me\b|myself\b|my\b)|"
    r"\btell me (?:(?:what|everything) you know )?about (?:me|myself)\b", re.I)

# "Who are the people in my life" and its variants — a READ about the user's
# relationships, not a request to save one. Scoped separately from
# SELF_QUERY_RE (which is general self-facts) because this one is specifically
# about PEOPLE, where list_contacts has real data recall alone doesn't.
#
# VERIFIED FAILURE 2026-08-18: this phrasing matched no rule, fell to the
# unscoped 44-tool route, and the model called `recall` twice then — on a pure
# read question — `remember`, WRITING a fact into permanent memory: "Hollis's
# family includes his mom (sam.rivera@example.com)". That address is the user's
# OWN email (see action_tools._own_address_guard), so the saved fact was not
# just an unwanted write on a read turn, it was wrong. `remember` is
# deliberately absent from this route's toolset — nothing here should be
# writable.
_PEOPLE_QUERY_RE = re.compile(
    r"\bwho\s+(?:are\s+)?the\s+people\s+in\s+my\s+life\b|"
    r"\bwho\s+is\s+in\s+my\s+life\b|"
    r"\bpeople\s+(?:close\s+to|important\s+to)\s+me\b|"
    r"\bwho\s+(?:do\s+i\s+know|are\s+my\s+(?:friends|contacts))\b", re.I)

# A question about the user's OWN named item — "what's my Amazon order", "my
# Costco receipt", "did I write down my Best Buy order" — is a lookup in what
# the user has written down or told Harbor. Left to the generic retrieval
# fallback it reached the model with `recall` and no instruction to search
# Apple Notes first, so only `recall` ran and a note the user had just written
# was never opened. The rule below forces `search_notes` first, `recall` behind.
#
# FALL-THROUGH ONLY. It is consulted from _route_request exactly where no rule
# produced a route and the request would otherwise reach the generic fallback
# — never as a claim, never merged into a compound, never ahead of the device,
# code, document, web or domain routes. A request any rule recognises therefore
# routes exactly as it did before, and so does any message with a second clause.
#
# POSSESSIVE ONLY. The user's own item is anchored by "my"/"our", which is what
# keeps public vocabulary out ("the executive order on AI", "boot order",
# "the Amazon order API", "the package from npm"). Two shapes, both inside ONE
# clause that opens with a lookup frame (what/where/which/show/find/check/get/
# tell me/did I write…) or is nothing but the noun phrase:
#   * "my <topic, 1-4 tokens> <item>"      — "my Best Buy order"
#   * "my <item> (from|at|for|with|on) <topic>" — "my order number at Best Buy"
# Single-token topics that are really adjectives ("my last order", "my usual
# order") and determiner/time topics ("my order for tomorrow", "...for the
# exam") do not match. Attribute words (limit, fee, API, docs, policy, page…)
# mean the user is asking ABOUT the thing, not for their record; a third-party
# speaker ("what did Dan say…", "Dan's…") or any say/tell/ask verb is excluded.
# The existing contracts also win: memory query/save/forget, self-query, an
# explicit other source (notes, email, calendar, messages…), write/compose/send
# intent, quoted text, mentions and prohibitions.
_NT_ITEM = (r"orders?(?:\s+(?:number|no\.?|status|id|details|info|confirmation))?|"
            r"receipt|booking|reservation|invoice|package|delivery|shipment")
_NT_DETERMINER = (
    r"the|a|an|my|our|your|his|her|their|this|that|these|those|its|me|us|you|him|"
    r"them|it|of|to|in|by|and|or|is|was|are|today|tonight|tomorrow|yesterday|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|next|every|each|"
    r"all|any|some")
_NT_ADJECTIVE = (
    r"last|latest|recent|current|new|usual|previous|first|regular|normal|old|"
    r"big|small|full|whole|entire|same|other|only|online|official|standard")
_NT_TOK = r"[\w&'’.\-]+"
_NT_POSSESSIVE = (
    r"\b(?:my|our)\s+(?:"
    # 2-4 token topics: the first token may be any non-determiner word, so
    # "Best Buy", "Old Navy", "Whole Foods", "Bed Bath & Beyond" all match.
    r"(?!(?:" + _NT_DETERMINER + r")\b)" + _NT_TOK + r"(?:\s+" + _NT_TOK + r"){1,3}"
    # 1-token topic: not an adjective ("my last order").
    r"|(?!(?:" + _NT_DETERMINER + r"|" + _NT_ADJECTIVE + r")\b)" + _NT_TOK +
    r")\s+(?:" + _NT_ITEM + r")\b")
_NT_PREPOSITION = (
    r"\b(?:my|our)\s+(?:" + _NT_ITEM + r")\s+(?:for|from|at|with|on)\s+"
    r"(?!(?:" + _NT_DETERMINER + r")\b)" + _NT_TOK)
_NAMED_TOPIC_RE = re.compile("(?:" + _NT_POSSESSIVE + "|" + _NT_PREPOSITION + ")", re.I)
_NT_FRAME_RE = re.compile(
    r"^\W{0,8}(?:(?:hey|hi|ok|okay|so|harbor|please|pls|can\s+you|could\s+you|would\s+you)\W{1,8}){0,3}"
    r"(?:(?:wh?at|waht|whta|wht)(?:['’]?s)?|where(?:['’]?s)?|which|show|find|look\s?up|"
    r"check|get|pull\s+up|tell\s+me|do\s+i\s+have|"
    r"did\s+i\s+(?:write|note|jot|save|put))\b", re.I)
_NT_ATTRIBUTE_RE = re.compile(
    r"\b(?:limits?|minimums?|maximums?|fees?|cut-?offs?|apis?|flow|processing|times?|"
    r"policy|policies|templates?|formats?|process|system|forms?|pages?|websites?|"
    r"sites?|docs?|documentation|rules?|guidelines?|requirements?|how\s+to|works?|"
    # A web/URL cue means the user is pointing at the public site, not a note.
    r"web|internet|online|www|https?)\b|\.(?:com|org|net|io|co)\b", re.I)
_NT_THIRD_PARTY_RE = re.compile(
    r"\b(?:say|says|said|tell|tells|told|ask|asks|asked|mention|mentions|mentioned)\b|"
    r"\b\w+['’]s\s+(?!(?:my|our)\b)\w+\s+(?:" + _NT_ITEM + r")\b", re.I)
_NT_CLAUSE_SPLIT_RE = re.compile(r"[;,]|\b(?:and|then|also|plus)\b", re.I)
_NT_MAX_CHARS = 300


def _remote_parity() -> bool:
    from service.inference.remote_policy import remote_parity
    return remote_parity()


def _strip_non_word(text: str) -> str:
    """Strip leading and trailing non-word characters in linear time (the obvious
    anchored-alternation regex backtracks quadratically on a long punctuation run)."""
    start, end = 0, len(text)
    while start < end and not (text[start].isalnum() or text[start] == "_"):
        start += 1
    while end > start and not (text[end - 1].isalnum() or text[end - 1] == "_"):
        end -= 1
    return text[start:end]


def _named_topic_lookup(text: str) -> bool:
    """Whether `text` is exactly one bounded lookup of the user's own named item
    (see the block comment above). Pure, bounded string matching; no I/O."""
    if not text or len(text) > _NT_MAX_CHARS:
        return False
    masked = mask_quoted(text)
    if '"…"' in masked or is_mention(text) or is_prohibition(text):
        return False
    clauses = [c.strip() for c in _NT_CLAUSE_SPLIT_RE.split(masked) if c.strip()]
    if len(clauses) != 1:
        return False
    clause = clauses[0]
    match = _NAMED_TOPIC_RE.search(clause)
    if not match:
        return False
    if not (_strip_non_word(clause) == match.group(0) or _NT_FRAME_RE.search(clause)):
        return False
    return not (MEMORY_SAVE_RE.search(clause) or MEMORY_FORGET_RE.search(clause)
                or MEMORY_QUERY_RE.search(clause) or SELF_QUERY_RE.search(clause)
                or _DATA_NOUN_RE.search(clause) or has_write_intent(clause)
                or _NT_ATTRIBUTE_RE.search(clause) or _NT_THIRD_PARTY_RE.search(clause))


# Requests with ONE exact, checkable answer that the model must not produce
# from its head. The system prompt already forbids this at length; that turned
# out not to be enough. Verified live: asked for the ISO week number of
# 2026-11-17 (correct: 47), the agent model reasoned "Use tool? No tool for date
# arithmetic" and answered 46, then 52 on a retry after the prompt was
# strengthened — confident, different each time, wrong both times.
#
# The failure is specific and worth naming: the model looks for a DEDICATED
# tool, doesn't find one, and treats that as license to compute manually —
# never considering run_shell or create_tool. So this doesn't restrict WHICH
# tool (unlike the memory rules); it only guarantees the first step is a tool
# call, which forecloses answering from memory. Same lesson as the the summarizer
# memory fix: prompt instructions lose to a model's own judgment, schema-level
# forcing doesn't.
# The user explicitly asking for a tool to be built. Forced rather than left to
# the model's judgment: verified live, "create a tool to do so" twice produced a
# prose refusal ("I can't create a tool that talks to Spotify's API…") with
# create_tool sitting right there in the offered schema. Guessing whether a tool
# is buildable is exactly what the model is bad at — create_tool's own checks
# (native-capability redirect, CANNOT_IMPLEMENT escape hatch, fabrication scan)
# give an accurate, specific reason, and they only run if it's actually called.
# So: always call it, and let the real answer come from the attempt.
CREATE_TOOL_RE = re.compile(
    r"\b(?:create|make|build|write|generate)\s+(?:me\s+)?(?:a|an|your own|the)?\s*"
    r"(?:new\s+)?tool\b|"
    r"\btool\s+(?:for|to)\s+(?:do|that|this)\b|"
    r"\bcreate a tool to do so\b", re.I)

COMPUTE_RE = re.compile(
    # calendar / date arithmetic
    r"\b(?:iso\s*)?week\s*(?:number|of the year)\b|"
    r"\bwhat day of the week\b|\bday of the year\b|"
    r"\b(?:how many|number of)\s+(?:business\s+|work(?:ing)?\s+|calendar\s+)?"
    r"(?:days?|weeks?|months?|years?|hours?|minutes?)\s+(?:until|till|between|from|since|ago)\b|"
    r"\bdays? (?:until|till|between|since)\b|"
    # a leap-year question about a SPECIFIC year is a computation; "what is a
    # leap year" is a definition and must stay ordinary chat.
    r"\bleap year\b(?=.*\b\d{4}\b)|\b\d{4}\b(?=.{0,20}\bleap year\b)|"
    # hashes / encodings
    r"\b(?:sha-?\d*|md5|crc32|checksum|base64|base32|hex(?:adecimal)?|url)\s*"
    r"(?:encode|decode|hash|sum)?\b(?=.*\b(?:of|for|this|string|encode|decode)\b)|"
    r"\b(?:encode|decode|hash)\b.*\b(?:base64|hex|sha|md5|url)\b|"
    # randomness / secrets
    r"\b(?:random|generate a|make a|create a)\s+(?:secure\s+)?"
    r"(?:password|passphrase|token|api[_ ]?key|uuid|guid|secret)\b|"
    r"\broll\s+(?:a\s+)?(?:\d*d\d+|dice|die)\b|\bshuffle\b|"
    r"\bpick (?:a |one )?random\b",
    re.I)


# "what's on my to-do list", "what do I need to do", "my tasks for today".
#
# This is an AGGREGATE question with no home domain, which is exactly what the
# router had no way to express. Reported live: asking for a to-do list searched
# only Notes. Two separate causes, both visible in the routes:
#   - "what's on my to do list" matched the calendar noun and got a subset of
#     exactly ONE tool (get_upcoming), so nothing else could be consulted.
#   - "to do list", "what do I need to do", "my tasks for today" matched
#     nothing at all and fell through to the undifferentiated 44-tool route —
#     the case measured worst at selection (2/3, and it reaches for whatever
#     looks vaguely relevant). Landing on search_notes is that failure exactly.
#
# The user's commitments genuinely live in five places at once: the calendar
# and Reminders (both via get_upcoming), Notes, mail, and texts. So this route
# offers all of them and the prompt tells the model to call them together —
# see loop.SYSTEM's aggregate-question rule.
# Reading or summarizing a FILE on disk — "summarize a PDF", "read this doc",
# "what's in that spreadsheet". Every phrasing of this landed on the unscoped
# route, whose 57 tool schemas are ~9,900 tokens — 62% of a 16,000-token
# window before a single message. Reported live: "Summarize a PDF" spent four
# list_dir calls hunting for the file, and the fourth result pushed the prompt
# past the window; oMLX rejected it with a bare 400 and the turn died.
#
# So this is a context-budget fix as much as a routing one. The job genuinely
# needs about five tools, and five tools is ~900 tokens instead of ~9,900.
#
# PLURALS matter here and were missing: `\bfolder\b` does not match "folders",
# so "organize my files"/"move my logs into folders" fell straight past this
# route to the undifferentiated full toolset — the configuration that measures
# worst at tool selection — even though they are as plainly file jobs as their
# singular forms. Found while adding the reorganize route (2026-08-16).
# "quit Notes", "close Calendar for me", "launch Safari": the whole request is
# one app command on a capitalized app name. Notes/Calendar/Mail are also data
# nouns, which sent these to a Notes or Calendar lookup (or to retrieval) where
# quit_app was never offered. Lowercase "open my calendar" keeps its
# deliberate app-or-read ambiguity.
_NAMED_APP_COMMAND_RE = re.compile(
    r"^\s*(?:(?:please|pls|can\s+you|could\s+you|hey)[,\s]+)*"
    r"(?P<verb>(?i:open|launch|quit|close))\s+"
    r"(?!.*\b(?i:e-?mails?|messages?|texts?|notes?\s+(?:about|on|for)|events?|files?|documents?|pdfs?|folders?)\s*[.!?]*$)"
    r"(?:(?-i:[A-Z])[\w.]*(?:\s+(?-i:[A-Z])[\w.]*)?(?:\s+(?i:app))?|"
    r"(?i:the)\s+(?-i:[A-Z])[\w.]*(?:\s+(?-i:[A-Z])[\w.]*)?\s+(?i:app))"
    r"(?:\s+(?i:for\s+me|now|please))?\s*[.!?]*\s*$")

# "where's my resume draft?", "where did I put my tax return?", "locate my
# lease": the whole request is finding one of the user's documents. A closed
# vocabulary of document kinds, so "where's my package" or "find my note about
# lattes" keep their own routes.
_FILE_LOCATE_RE = re.compile(
    r"^\s*(?:(?:please|pls|can\s+you|could\s+you|hey)[,\s]+)*"
    r"(?:where(?:'s|\s+is|\s+are)\s+|where\s+did\s+i\s+(?:put|save|leave|store|stash)\s+|"
    r"(?:find|locate)\s+)(?:my|the)\s+(?:[\w'-]+\s+){0,3}"
    r"(?:drafts?|resumes?|cv|tax\s+returns?|invoices?|receipts?|reports?|essays?|"
    r"papers?|thesis|spreadsheets?|presentations?|slides|decks?|contracts?|leases?|forms?|"
    r"documents?|docs?|files?|pdfs?|scans?|manuscripts?|proposals?|letters?|transcripts?|"
    r"certificates?|w-?2s?|1099s?)"
    r"(?:\s+(?:file|doc|document|pdf))?\s*[?.!]*\s*$", re.I)


# read_file covers text and PDFs WITH a text layer; list_dir is how an unnamed
# file gets found. run_shell stays for the formats the others can't open.
#
# describe_image used to be here, to cover scans and screenshots. Harbor has no
# vision model any more, so a scanned PDF or an image file genuinely cannot be
# read — read_file says so plainly (see builtin.py) rather than pointing at a
# tool that no longer exists. If that capability is wanted back,
# `unlimited-ocr-mxfp8-mlx` is already installed and is an OCR model rather
# than a chat VLM — much cheaper than re-rostering vision.
#
# THE SAFETY PROPERTY THIS ROUTE EXISTS TO GUARANTEE (2026-08-16): "reorganize
# the harbor debug logs in my downloads folder" once reached a toolset with no
# way to move anything, so the model fell back to run_shell and `rm -rf`'d
# three weeks of logs without ever running a move. See builtin.move_path. The
# fix was giving this domain a move primitive; the invariant that actually
# matters going forward is that `move_path` stays reliably OFFERED whenever
# this route fires, so the model never again has a reason to reach for rm.
#
# RETRIEVAL SINCE 2026-08-21, same reasoning as the apps/media and device
# routes (see _mk_scoped's `subset=None` doc) — this domain had grown to 22
# hand-written tools, well past the reliable menu size, with the SAME
# reachability trap _APPS_MEDIA_TOOLS had: a new tool here needed remembering
# to add to this list by hand, or it stayed registered-but-unreachable (this is
# exactly how find_files went dark for a full diagnosis cycle — see the
# 2026-08-18 note this used to carry).
#
# Verified the safety property survives the switch, not just assumed it does:
# `move_path` scores in retrieval's top-7 for both "reorganize my downloads
# folder" and "move my logs into folders by date" (measured 2026-08-21), and
# `run_shell` is separately PINNED in every retrieval result regardless of
# score (see router/semantic.py's `_PINNED`) — so the escape hatch this
# comment worried about losing is structurally guaranteed present, not just
# likely present.
# (the two _DOCUMENT_RE-matched routes below both pass subset=None to
# _mk_scoped — retrieval fills the tools per the reasoning above)

# Tidying/filing/reorganizing, as opposed to reading a document. Same toolset,
# but the request is about MOVING files rather than opening one — which changes
# what "done" means, so it gets its own route reason and drops the read-oriented
# multi_round/after pair that only makes sense for find-then-read.
_REORGANIZE_RE = re.compile(
    r"\b(?:reorgani[sz]e|organi[sz]e|tidy|clean\s+up|sort|group|rearrange|"
    r"consolidate|file\s+away|move)\b", re.I)

# Does the request name something CONCRETE to act on — a real folder, a real
# path, or a recognisable class of file? Deliberately NARROWER than LOCATION_RE,
# which matches the bare words "folder", "directory" and "my files" and so calls
# "reorganize my files" located when it names nothing at all.
#
# WHY THIS EXISTS (measured 2026-08-18). "reorganize my files" names no target,
# so the model has to invent one. Over 10 runs Ling-3.0-tiny listed the whole
# home directory, then `/Users/`, and answered with a raw directory dump every
# single time — never once a sentence of its own. Agents-A1 sometimes asked
# which folder, which is the correct behaviour, but only sometimes.
#
# An unanchored reorganize is also the most DANGEROUS shape this route has: the
# implied scope is the user's entire home directory, and the job is moving
# files. Asking one short question costs a turn; guessing costs the user their
# layout. Compare _CLARIFY_CHANNEL_HINT, which makes the same trade for a send
# whose channel wasn't named.
_CONCRETE_TARGET_RE = re.compile(
    # a real folder by name
    r"\b(?:downloads?|desktop|documents?|pictures?|photos|movies?|music|"
    r"applications|library|projects?|trash|icloud|dropbox)\b|"
    # an explicit path — `~/…`, `/abs/path`, or a Windows-ish drive letter
    r"(?:^|\s)~[/\\]|(?:^|\s)/(?:[\w.-]+/)*[\w.-]+|"
    # a recognisable class of file, or any bare extension
    r"\b(?:logs?|pdfs?|docx?|xlsx?|pptx?|csvs?|screenshots?|images?|videos?|"
    r"invoices?|receipts?|backups?|spreadsheets?|presentations?|debug)\b|"
    r"\.\w{2,4}\b", re.I)

# ---------------------------------------------------------------------------
# Routes added because they were the biggest populations still landing on the
# undifferentiated full-toolset route.
#
# Measured 2026-08-08: 24 of 55 registered tools were reachable ONLY by falling
# through to the unscoped route — 44% of the registry with no home of its own.
# They cluster cleanly, and each cluster below is one of those clusters. This
# is the same pattern _domain_subset already uses for mail/messages/calendar/
# notes; the clusters simply never got written.
#
# A data noun anywhere in the request disqualifies all three: "open my calendar"
# genuinely could mean open_app OR get_upcoming, and the full toolset letting
# the model choose is better than a device-control subset that has forced the
# answer. Keeps those on exactly the route they take today.
_DATA_NOUN_RE = re.compile(
    r"\b(cal[ae]ndar|agenda|e-?mails?|inbox|mail|messages?|texts?|imessages?|"
    r"notes?|reminders?|events?|meetings?|appointments?)\b", re.I)

# Device state and settings.
_SYSTEM_CONTROL_RE = re.compile(
    r"\bwi-?fi\b|\bbluetooth\b|"
    r"\bbatter(?:y|ies)\b|\bcharging\b|\bcharge\s+(?:level|percent)|"
    r"\bclipboard\b|\bwhat\s+did\s+i\s+copy\b|"
    r"\bkeyboard\s+(?:backlight|light|lighting)\b|"
    r"\b(?:internet|network|wi-?fi)\s+speed\b|\bspeed\s?test\b", re.I)


# ---------------------------------------------------------------------------
# ROUTER-DIRECT DISPATCH
#
# When a rule identifies not just WHICH tool but its ARGUMENTS too, the call is
# already fully determined and the model's selection step is re-deriving a
# conclusion this regex has already reached. That step is ~3-3.5s of a ~5s
# one-tool turn. `RouteDecision.direct_calls` carries the resolved calls;
# run_agent executes them through the ordinary decide()/approver/run_tool/audit
# path before its first model call, so the loop opens on what is already a
# narration step.
#
# The quality argument is as strong as the speed one: a tool the router has
# already CALLED cannot be skipped in favour of an answer from the model's own
# memory, which is a verified failure mode on exactly these zero-argument reads.
#
# A route that sets direct_calls must NOT also set expect_tool_first or
# force_first_tool — both make step 0 a forced SELECTION step again, which is
# the step this mechanism exists to skip. _mk_direct enforces that rather than
# leaving it to each call site.

# Each entry is (tool, the phrasings that unambiguously mean it). Zero-argument
# tools only: there is nothing in the request that could change the call.
_DIRECT_DEVICE_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("system_status", re.compile(
        r"(?:\bbatter(?:y|ies)\b|\bcharging\b|\bcharge\s+(?:level|percent))"
        # Excludes two real false positives, both WRONG-ACTION bugs rather
        # than just missed offers: "put my mac in battery SAVER" was
        # direct-dispatched to a READ (battery charge %) instead of the WRITE
        # it actually named (toggle_setting low_power_mode); "which apps are
        # EATING my battery" asks about per-app usage, which
        # the battery section cannot report at all — list_running_apps is the
        # tool that can. Checked 2026-08-19 via test_alias_reachability.py.
        r"(?!\s*(?:saver|save)\b)(?<!eating\smy\sbattery)", re.I)),
    # Clipboard is INTERROGATIVE-ONLY, unlike _SYSTEM_CONTROL_RE's bare
    # `\bclipboard\b`. That bare alternation also fires on "copy this to my
    # clipboard" — a WRITE, whose arguments the router has not resolved and
    # must never pre-dispatch a read in place of.
    ("clipboard_read", re.compile(
        r"\bwhat(?:'?s| is| did\s+i)\b[^?]{0,24}\b(?:clipboard|copied|copy)\b|"
        r"\bclipboard\s+(?:contents?|say)\b|"
        r"\bread\b[^?]{0,16}\bclipboard\b", re.I)),
]


def _direct_device_call(t: str) -> list[tuple[str, dict]]:
    """The one zero-argument device tool this request unambiguously names.

    Empty unless EXACTLY ONE pattern matched. "what's my battery and lock my
    screen" names two, and once a direct call has run step 0 becomes a
    thinking-off narration step — so pre-dispatching only the first would
    silently drop the second. Ambiguity falls back to the ordinary scoped
    route, which still answers correctly, just one model call slower.
    """
    if _DEVICE_WRITE_RE.search(t) or _CONDITIONAL_RE.search(t):
        return []
    hits = [name for name, rx in _DEVICE_REQUESTS if rx.fullmatch(t.strip())]
    return [(hits[0], dict(_DIRECT_DEVICE_ARGS.get(hits[0], {})))] if len(hits) == 1 else []


# The battery patterns above dispatch the merged status tool's battery section;
# every other device pattern names a zero-argument tool.
_DIRECT_DEVICE_ARGS = {"system_status": {"section": "battery"}}


# "summarize my inbox" and nothing else. Anchored start-to-end on purpose:
# summarize_emails/summarize_messages take period/day/count/unread/account, so
# ANY qualifier ("summarize my unread email", "summarize my texts from mom
# yesterday") is an argument the router has NOT resolved — it must fail this
# match and fall through to the ordinary route, where the model extracts it.
_DIRECT_SUMMARY_RE = re.compile(
    r"^(?:can\s+you\s+|could\s+you\s+|please\s+)?"
    r"(?:give\s+me\s+a\s+|do\s+a\s+)?"
    r"(?:summari[sz]e|summary\s+of|recap\s+of|recap)\s+"
    r"(?:my\s+|the\s+)?"
    r"(?P<domain>inbox|e-?mails?|mail|messages?|texts?|imessages?)"
    r"[\s.!?]*$", re.I)

# Whole-request grammar only: dates are arguments, additional people/sources,
# delivery instructions, read-state questions and follow-ups need normal routing.
_DATED_MESSAGES_SUMMARY_RE = re.compile(
    r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:"
    r"(?:summari[sz]e|recap|show\s+me)\s+(?:my\s+|the\s+)?(?:messages|texts|imessages)|"
    r"(?:what(?:'s| is| are)\s+(?:on|in)\s+my\s+(?:messages|texts|imessages)))"
    r"\s+(?:(?:for|from|on)\s+)?(?P<day>today|yesterday|\d{4}-\d{2}-\d{2})[\s.!?]*$", re.I)


def _dated_messages_summary_args(text: str) -> dict | None:
    match = _DATED_MESSAGES_SUMMARY_RE.fullmatch(text.strip())
    return {"day": match.group("day").lower()} if match else None


# “Send me my email summaries” uses conversational “send me” to mean “show
# me”, with Harbor itself as the destination. It names no recipient or delivery
# channel and must stay a local read. The anchored scope prevents this from
# swallowing real sends such as “send my email summary to Mom”.
_INLINE_EMAIL_SUMMARY_RE = re.compile(
    r"^(?:can\s+you\s+|could\s+you\s+|please\s+)?(?:"
    r"(?:send|show|give|tell)\s+me\s+(?:my\s+|the\s+)?"
    r"(?:e-?mail|inbox)\s+(?:summary|summaries|digest|recap)|"
    r"what\s+are\s+(?:my\s+|the\s+)?(?:e-?mail|inbox)\s+"
    r"(?:summary|summaries|digest|recap))"
    r"(?:\s+(?:for|from)\s+(?P<scope>today|yesterday|"
    r"(?:this|last|past)\s+(?:day|week|month|year)|"
    r"(?:last|past)\s+\d+\s+(?:days?|weeks?|months?)|"
    r"\d{4}-\d{2}(?:-\d{2})?))?[\s.!?]*$", re.I)


def _inline_email_summary_args(text: str) -> dict | None:
    match = _INLINE_EMAIL_SUMMARY_RE.match(text.strip())
    if not match:
        return None
    scope = (match.group("scope") or "").lower()
    if scope in {"today", "yesterday"}:
        return {"day": scope}
    if scope:
        return {"period": scope}
    return {}

# A specific inbox lookup is a search, not an inbox digest. This exact shape
# was misrouted to summarize_emails, which received no PlayStation query and
# confidently summarized unrelated NSU mail instead.
_DIRECT_EMAIL_SEARCH_RE = re.compile(
    r"^(?:can\s+you\s+|could\s+you\s+|please\s+)?"
    r"(?:check|search|look\s+(?:in|through)|find)\s+"
    r"(?:my\s+|the\s+)?(?:e-?mails?|mail|inbox)\s+"
    r"(?:for|about)\s+(?P<query>.+?)[\s.!?]*$", re.I)


def _email_search_query(text: str) -> str | None:
    match = _DIRECT_EMAIL_SEARCH_RE.match(text.strip())
    if not match:
        return None
    query = match.group("query").strip(" .!?")
    vendor = re.fullmatch(
        r"(?:purchases?|orders?|receipts?|transactions?|charges?)\s+from\s+(.+)",
        query, re.I)
    # Import locally to avoid reads -> router's source-exclusion dependency cycle.
    from service.workflows.reads import _sender_phrase
    return _sender_phrase(vendor.group(1) if vendor else query)


_PRIVATE_QUERY_PREFIX = (
    r"(?:(?:please\s+)?(?:can|could|would)\s+you\s+)?"
    r"(?:please\s+)?(?:tell\s+me\s+)?"
)
_TOPICAL_EMAIL_LOOKUP_RE = re.compile(
    r"^" + _PRIVATE_QUERY_PREFIX
    + r"(?:what(?:'s|\s+is)\s+(?:on|in)|is\s+there\s+anything\s+(?:on|in))\s+"
    r"(?:my\s+|the\s+)?(?:e-?mails?|inbox)\s+(?:regarding|about|for)"
    r"(?:\s+(?P<query>.*?))?[\s.!?]*$",
    re.I | re.S,
)
_WEEKLY_PERSONAL_TOPIC_RES = (
    re.compile(
        r"^" + _PRIVATE_QUERY_PREFIX
        + r"is\s+there\s+anything\s+about\s+(?P<topic>[^?;]{1,80}?)\s+"
        r"(?:that\s+)?i\s+should\s+know(?:\s+about)?\s+for\s+"
        r"(?P<period>this|next)\s+week[\s.!?]*$", re.I),
    re.compile(
        r"^" + _PRIVATE_QUERY_PREFIX
        + r"is\s+there\s+anything\s+(?:that\s+)?i\s+should\s+know\s+about\s+"
        r"(?P<topic>[^?;]{1,80}?)\s+for\s+(?P<period>this|next)\s+week[\s.!?]*$",
        re.I),
    re.compile(
        r"^" + _PRIVATE_QUERY_PREFIX
        + r"for\s+(?P<period>this|next)\s+week\s+is\s+there\s+anything\s+about\s+"
        r"(?P<topic>[^?;]{1,80}?)\s+(?:that\s+)?i\s+should\s+know(?:\s+about)?[\s.!?]*$",
        re.I),
    re.compile(
        r"^" + _PRIVATE_QUERY_PREFIX
        + r"is\s+there\s+anything\s+for\s+(?P<period>this|next)\s+week\s+"
        r"(?:that\s+)?i\s+should\s+know\s+about\s+(?P<topic>[^?;]{1,80}?)[\s.!?]*$",
        re.I),
)
_TOMORROW_AGENDA_RE = re.compile(
    r"^" + _PRIVATE_QUERY_PREFIX
    + r"(?:what(?:'s|\s+is)\s+(?:up|on)|what\s+do\s+i\s+have|"
    r"what\s+am\s+i\s+doing|what\s+are\s+my\s+plans|any\s+plans|"
    r"what(?:'s|\s+is)\s+my\s+(?:plan|agenda|schedule)|show\s+me\s+my\s+plan)\s+"
    r"(?:for\s+)?" + _TOMORROW_WORD + r"[\s.!?]*$",
    re.I,
)
_TOMORROW_TODO_RE = re.compile(
    r"^" + _PRIVATE_QUERY_PREFIX
    + r"(?:what\s+do\s+i\s+(?:have|need)\s+to\s+do|"
    r"what(?:'s|\s+is)\s+on\s+(?:my\s+)?(?:to[-\s]?do|do)\s+list|"
    + _PREPARE_ASK + r")\s+"
    r"(?:for\s+)?" + _TOMORROW_WORD + r"[\s.!?]*$",
    re.I,
)


def _canonical_private_topic(text: str) -> str:
    topic = re.sub(r"^anything\s+", "", text.strip(" .!?"), flags=re.I)
    topic = re.sub(r"\b(?:fiancial|finacial|finanicial)\b", "financial", topic, flags=re.I)
    topic = re.sub(r"\b(?:securty|secuirty)\b", "security", topic, flags=re.I)
    return re.sub(r"\s+", " ", topic).strip()


_TOPICAL_RECEIPT = r"(?:today|yesterday|(?:this|last)\s+(?:week|month))"
_TOPICAL_RECEIPT_RE = re.compile(
    r"(?:\s*(?:for|from|during|on)\s+)?(?P<receipt>" + _TOPICAL_RECEIPT + r")", re.I)


def _topical_mail_contract(text: str) -> _TopicalMailContract:
    # Discover clause boundaries on a length-preserving mask, then extract
    # authored bytes from the original. Neither source-policy normalization nor
    # typo correction is permitted inside the literal topic.
    masked = _normalize_source_apostrophes(_routing_quote_mask(text))
    boundaries = [(m.start(), m.end()) for m in re.finditer(r"[;,]|(?<=[.!?])\s+", masked)]
    boundaries += [(m.start(), m.end()) for m in re.finditer(
        r"\s+(?:and|but)\s+(?=" + _PRIVATE_POLICY_START + r")", masked, re.I)]
    leading = re.match(r"^(" + _PRIVATE_SOURCE_DENIAL_TEXT + r")\s+(?:and|but)\s+"
                       r"(?=(?:is|what|for|can|could|please)\b)", masked, re.I)
    if leading:
        boundaries.append((leading.end(1), leading.end()))
    boundaries += [(m.start(), m.end()) for m in re.finditer(
        r"\s+(?=without\s+" + _PRIVATE_SOURCE_ACTION + r"\s+(?:my\s+)?"
        + _PRIVATE_SOURCE_NAME + r"[.!?\s]*$)", masked, re.I)]
    bodies = []
    forbidden = set()
    start = 0
    pieces = []
    for left, right in sorted(set(boundaries)):
        if left < start:
            continue
        pieces.append((start, left))
        start = right
    pieces.append((start, len(text)))
    for left, right in pieces:
        original = text[left:right]
        probe = re.sub(r"^(?:and|but)\s+", "", masked[left:right].strip(" .!?\t\r\n"), flags=re.I)
        if not original.strip():
            continue
        if (_NO_WEB_POLICY_CLAUSE_RE.fullmatch(probe)
                or _PRIVATE_SOURCE_DENIAL_CLAUSE_RE.fullmatch(probe)):
            forbidden.update(_private_read_policy(probe)[1])
        else:
            bodies.append((left, original))
    # Established smart apostrophes are syntax-compatible with ASCII. This
    # mapping replaces one codepoint with one codepoint, so match offsets still
    # address the original body; only recognition sees the normalized copy.
    matches = [(offset, body, _TOPICAL_EMAIL_LOOKUP_RE.fullmatch(
                   _normalize_source_apostrophes(body.strip())))
               for offset, body in bodies]
    matches = [(offset, body, match) for offset, body, match in matches if match]
    if not matches:
        return _TopicalMailContract("unrecognized", text)
    contract = _TopicalMailContract("incomplete", text, forbidden=frozenset(forbidden))
    if "view_emails" in forbidden:
        return replace(contract, state="denied")
    if len(matches) != 1 or len(bodies) != 1:
        return contract
    offset, body, match = matches[0]
    query_start, query_end = match.span("query")
    tail = body.strip()[query_start:query_end].strip() if query_start >= 0 else ""
    quoted = _ROUTING_QUOTED_SPAN_RE.match(tail)
    receipt = None
    literal_span = None
    if quoted:
        query = quoted.group()[1:-1]
        outside = tail[quoted.end():]
        residue = outside.strip()
        if residue:
            if not outside[0].isspace():
                return contract
            receipt = _TOPICAL_RECEIPT_RE.fullmatch(residue)
            if receipt is None:
                return contract
        if not query.strip():
            return contract
        # Offsets refer to the original request, including outer delimiters.
        left = offset + len(body) - len(body.lstrip()) + match.start("query")
        literal_span = (left, left + quoted.end())
    else:
        # Normalize the existing unquoted "anything <topic>" form before
        # separating a date; "anything today" still names the topic today.
        plain = _canonical_private_topic(tail)
        date = re.fullmatch(r"(?P<topic>.+?)\s+(?:(?:for|from|during|on)\s+)?"
                            r"(?P<receipt>" + _TOPICAL_RECEIPT + r")", plain, re.I)
        query = date.group("topic") if date else plain
        # A structural lexical token, not a vocabulary of favored topics.
        if not re.fullmatch(r"[^\W_]+(?:[-'’][^\W_]+)*", query):
            return contract
        receipt = date
    value = re.sub(r"\s+", " ", receipt.group("receipt").lower()) if receipt else ""
    key = ("day" if value in {"today", "yesterday"} else "period") if value else ""
    return replace(contract, state="complete", query=query, literal_span=literal_span,
                   receipt_key=key, receipt_value=value)


def _topical_email_args(text: str) -> dict | None:
    contract = _topical_mail_contract(text)
    return contract.arguments() if contract.state == "complete" else None


def _weekly_personal_topic_args(text: str) -> tuple[str, str] | None:
    match = None
    for pattern in _WEEKLY_PERSONAL_TOPIC_RES:
        match = pattern.fullmatch(text.strip())
        if match:
            break
    if not match:
        return None
    topic = _canonical_private_topic(match.group("topic"))
    period = f"{match.group('period').lower()} week"
    return (topic, period) if topic else None


def _tomorrow_agenda_args(text: str) -> dict | None:
    if not _TOMORROW_AGENDA_RE.fullmatch(text.strip()):
        return None
    return {"period": "tomorrow", "calendar_only": not bool(re.search(r"\bmy\s+plan\b", text, re.I))}


def _tomorrow_target_day() -> str:
    """Supply the local target date so narration need not reason about 'today'."""
    from datetime import datetime
    from service.tools.timeranges import resolve_span

    start, _, _ = resolve_span("tomorrow")
    return datetime.fromtimestamp(start).strftime("%A, %Y-%m-%d")


# "How far back can you check my email" — a question about HARBOR'S OWN REACH,
# not the user's data. Direct-dispatched to search_coverage.py (see its
# module docstring for why this is a tool call rather than a prompt
# instruction): asked to just answer directly from what it already knows, the
# model called summarize_emails and dumped an inbox digest — TWICE, on two
# separate live replays after the prompt was tightened in between. A range
# question needs a range answer regardless of what the model does with it, so
# this makes the answer deterministic instead of re-tuning the prose a third
# time.
#
# Domain is OPTIONAL and unanchored at the end (unlike _DIRECT_SUMMARY_RE) —
# "how far back can you search" with no domain named is exactly the shape that
# should report on everything, which search_coverage(source="") already does.
_SEARCH_COVERAGE_RE = re.compile(
    r"\bhow\s+far\s+back\s+(?:can|do|does)\s+(?:you|your|harbor)\b|"
    r"\bhow\s+far\s+back\s+(?:harbor|you)\s+can\s+"
    r"(?:check|search|see|read|reach|find|look|go\s+back)\b|"
    r"\bhow\s+(?:many|much)\b.*\b(?:can|do|does)\s+(?:you|harbor)\s+"
    r"(?:check|search|see|read|reach|find|look|go\s+back)\b|"
    r"\b(?:what'?s|what\s+is)\s+(?:the\s+)?(?:oldest|search\s+)?range\b", re.I)
# (source key for search_coverage.py, pattern) — first match wins, so email is
# ordered before the generic \bhistory\b in case a phrasing names both.
_SEARCH_COVERAGE_DOMAINS = [
    ("email", re.compile(r"\be-?mails?\b|\binbox\b", re.I)),
    ("messages", re.compile(r"\b(?:messages?|texts?|imessage|sms)\b", re.I)),
    ("calendar", re.compile(r"\bcalendar|reminders?|schedule\b", re.I)),
    ("notes", re.compile(r"\bnotes?\b", re.I)),
    ("browser", re.compile(r"\bbrows(?:er|ing)|history\b", re.I)),
]

# A new user's questions about Harbor itself: who it is, what it can do, whether
# their data is private, how to use it. Each is the WHOLE prompt (optional
# greeting and trailing punctuation), never a clause inside a request, and goes
# router-direct to harbor_capabilities(topic=...), whose answer is written and
# live-state checked in service/harbor_about.py. Before this, "who are you" and
# "is my data private" fell to the ambiguous route and a model improvised an
# answer (or tried tools) while it was often still loading on a first launch.
_SELF_LEAD = r"^\s*(?:(?:hey|hi|hello|ok|okay|so|harbor)[,!\s]+)*"
_SELF_END = r"\s*(?:,?\s*harbor)?\s*[?.!]*\s*$"
_SELF_IDENTITY_RE = re.compile(
    _SELF_LEAD + r"(?:who\s+(?:are\s+you|is\s+harbor)|what\s+are\s+you|what(?:'?s|\s+is)\s+harbor|"
    r"what(?:'?s|\s+is)\s+your\s+name|tell\s+me\s+(?:a\s+(?:little\s+)?bit\s+)?about\s+yourself|"
    r"introduce\s+yourself|are\s+you\s+(?:an?\s+)?(?:ai|bot|robot|chatbot|chatgpt|siri|human|person))"
    + _SELF_END, re.I)
_SELF_OVERVIEW_RE = re.compile(
    _SELF_LEAD + r"(?:what\s+(?:else\s+)?(?:can|could)\s+(?:you|harbor)\s+(?:do|help\s+(?:me\s+)?with)"
    r"(?:\s+for\s+me)?|what\s+(?:do|does)\s+(?:you|harbor)\s+do|"
    r"what\s+are\s+you\s+(?:able\s+to\s+do|good\s+(?:at|for)|for))" + _SELF_END, re.I)
_SELF_PRIVACY_RE = re.compile(
    _SELF_LEAD + r"(?:(?:is|are)\s+(?:my\s+)?(?:data|info|information|stuff|files|emails?|messages?|chats?)"
    r"\s+(?:private|safe|secure|kept\s+local|local|on\s+my\s+mac)|"
    # Not "is it/this private?": mid-conversation that is about the thing just
    # discussed (a document, a link), not about Harbor.
    r"(?:is|are)\s+(?:harbor|you|this\s+app)\s+(?:private|safe|secure|local)|"
    r"how\s+(?:private|safe|secure)\s+(?:is\s+(?:my\s+data|harbor|this\s+app)|are\s+you)|"
    r"where\s+(?:does|do|is|are)\s+my\s+(?:data|info|information|emails?|messages?)"
    r"\s+(?:go|goes|stored|kept|sent|saved)|"
    r"(?:do|does|will)\s+(?:you|harbor)\s+(?:send|share|upload|sell|store|keep|see|read)\s+my\s+"
    r"(?:data|info|information|emails?|messages?|texts?|files)(?:\s+(?:to|in)\s+the\s+cloud|\s+online"
    r"|\s+anywhere)?|"
    r"(?:does|do)\s+(?:my\s+data|anything|harbor|you)\s+(?:leave|go\s+off)\s+(?:my|this)\s+mac|"
    r"what\s+(?:data|information|info)\s+do\s+you\s+(?:collect|store|keep|see|have|send)|"
    r"(?:what\s+about\s+)?privacy)" + _SELF_END, re.I)
# How-to verbs and Harbor's own features, for "how do I <verb> <feature> in Harbor".
_SELF_FEATURE_VERB = (r"(?:set\s+up|setup|connect|disconnect|link|turn\s+(?:on|off)|switch\s+(?:on|off)|"
                      r"enable|disable|change|edit|reset|open|find|use|see|view|show|hide|pin|unpin|"
                      r"add|remove|erase|clear|delete|grant|allow|update|"
                      r"(?:log|sign)\s*(?:in|out)(?:\s*to|\s+of)?|give|send|leave|get)")
_SELF_FEATURE = (r"(?:notch|brief|day(?:\s+tab)?|ask(?:\s+tab)?|settings?|tone|name|memory|memories|"
                 r"about\s+you|profile|google(?:\s+account)?|gmail|shortcuts?|hotkey|keyboard\s+shortcut|"
                 r"notifications?|sources?|permissions?|access|model|cloud(?:\s+model)?|"
                 r"research(?:\s+mode)?|debug\s+mode|chats?|chat\s+history|history|"
                 r"getting\s+to\s+know\s+you|menu\s+bar\s+icon|feedback|help|account)")
_SELF_HOWTO_RE = re.compile(
    _SELF_LEAD + r"(?:help|help\s+me\s+get\s+started|getting\s+started|"
    r"how\s+(?:do|can|should)\s+i\s+(?:use|get\s+started\s+with|start\s+using|set\s+up|work\s+with|"
    r"talk\s+to|open|launch|find|summon)\s+(?:you|harbor|this\s+app)|"
    r"how\s+(?:do|can)\s+i\s+get\s+started|how\s+(?:does|do)\s+(?:harbor|you)\s+work|"
    r"how\s+(?:do|can)\s+i\s+(?:connect|link|add|set\s+up)\s+(?:my\s+)?(?:google|gmail|google\s+calendar)"
    r"(?:\s+account)?(?:\s+(?:to|with)\s+(?:you|harbor))?|"
    # The catch-all needs Harbor itself as the object ("quit harbor", "open the
    # brief tab"), or a set-up verb on one of Harbor's own features "in Harbor"
    # ("change the tone in Harbor"). A trailing ", Harbor" is only an address:
    # "how do I reply to Sam, Harbor?" is a request about Sam, and "how do I
    # write a cover letter in Harbor" is a task to do, not a feature to explain.
    # Help, feedback and signing in are about Harbor even with a preposition:
    # "how can I get help with Harbor", "give feedback on Harbor", "log in to Harbor".
    r"how\s+(?:do|can)\s+i\s+(?:get\s+(?:some\s+)?help\s+(?:with|using|on|for)|"
    r"(?:give|send|leave|share)\s+(?:some\s+)?feedback\s+(?:on|about|for|to)|"
    r"(?:log|sign)\s*(?:in|on)(?:\s*to)?|(?:log|sign)\s+out\s+of)\s+(?:harbor|this\s+app)|"
    r"how\s+(?:do|can)\s+i\s+(?:(?!(?:in|with|on|to|from|using|for|via)\s)[a-z']+\s+){1,3}?"
    r"(?:harbor|this\s+app|the\s+notch|"
    r"the\s+(?:brief|day|ask)\s+tab|(?:harbor'?s|your)\s+(?:settings|shortcuts?|hotkey|notch|panel|memory))|"
    r"how\s+(?:do|can)\s+i\s+" + _SELF_FEATURE_VERB + r"\s+(?:(?:the|my|a|an)\s+)?"
    + _SELF_FEATURE + r"\s+(?:in|on|for)\s+harbor)" + _SELF_END, re.I)


def _self_question_topic(t: str) -> str:
    """'identity', 'overview', 'privacy' or 'howto' for a question about Harbor
    itself, else ''. Never matches a request with work in it."""
    for topic, pattern in (("identity", _SELF_IDENTITY_RE), ("overview", _SELF_OVERVIEW_RE),
                           ("privacy", _SELF_PRIVACY_RE), ("howto", _SELF_HOWTO_RE)):
        if pattern.match(t):
            return topic
    return ""

_LOW_POWER_CONDITIONAL_RE = re.compile(
    r"\bif\b[^.?!]{0,80}\bbattery\b[^.?!]{0,40}\bbelow\s+(\d{1,3})\s*%"
    r"[^.?!]{0,100}\b(?:low\s+power\s+mode|battery\s+saver)\b", re.I)

# Launching/quitting apps and controlling playback.
_APPS_MEDIA_RE = re.compile(
    # "open Safari", "quit spotify", "launch the app". Deliberately accepts a
    # LOWERCASE target as well as the capitalized proper-noun form used
    # elsewhere in this file — people type "open safari" at least as often as
    # "open Safari", and requiring the capital sent exactly those to the
    # undifferentiated route. Enumerating app names instead was rejected for
    # the reason LOCATION_RE already documents: there is always another one.
    # Requests naming a FILE are excluded by the _DOCUMENT_RE guard at the call
    # site, so "open the pdf" still reaches the document tools.
    # Playback phrases ("play some music", "next track") were dropped with the
    # music and play_audio tools (retired 2026-10): nothing here can play.
    r"\b(?:open|launch|start|quit|close|kill)\s+(?:the\s+|my\s+)?[\w.]+", re.I)
# window_control / list_running_apps joined 2026-08-19 (switch_app, named in
# the deny lists below, is not a built-in; open_app focuses an app): this
# route claims "close this window" and "switch to Safari", so those requests
# never reach the semantic fallback, and a hand-written subset frozen at
# open/quit/music/spotify meant the window tools were registered and
# unreachable — no error, just the old behavior. That kept happening as the
# domain grew (force_quit_app, manage_spaces, play_podcast/audiobook/ambient/
# radio/streaming, set_timer, stopwatch, place_call all landed here piecemeal
# the same way) until the list reached 18 tools — past the reliable menu size
# (see _mk_scoped's docstring) and still one edit away from staling out again
# on the next addition.
#
# RETRIEVAL SINCE 2026-08-21 (measured: 5/5 -> 5/5 and 5/5 -> 5/5 unchanged,
# 2/5 -> 4/5 and 3/5 -> 5/5 improved, on the two prompts where the 18-tool menu
# was actually causing wrong picks — see _mk_scoped's `subset=None` doc). The
# regex below still claims the request; only the static list is gone, so a
# tool registered in this domain tomorrow is reachable the moment it exists
# rather than needing a fourth hand-edit here.

# Possible external-information domains. These cues offer a small tool menu;
# they do not prove that a lookup is needed or select a tool for the model.
_WEB_RE = re.compile(
    r"\b(?:stocks?|tickers?|equities|portfolio)\b|"
    r"\bweather\b|\bforecast\b|\btemperature\b[^.?!]{0,20}\b(?:in|at|outside|today)\b|"
    # Weather asked without the word: "will I need a jacket tomorrow?",
    # "will it be warm in Oakland tomorrow?", "is it going to rain today?".
    + _WEATHER_CONDITION + r"|"
    # "where is Apple trading right now?", "price check on Nvidia".
    r"\btrading\s+(?:at\s+|right\s+now|now|today)|\bprice\s+check\s+on\b|"
    r"\b(?:search|research|look\s+up|find)\b[^.?!]{0,35}\b(?:web|online|internet|sources?)\b|"
    # `price` not `prices?` was missing the plural form — "check the stock
    # prices for my stocks" (2026-08-18) fell through to the ambiguous 16-tool
    # route instead of the 2-3 tool web route, entirely because of the missing
    # 's'. \b after a bare "price" never matches "prices" (no boundary between
    # two word characters), so the singular-only pattern silently excluded the
    # most natural way to ask about more than one stock.
    r"\b(?:stock|share)s?\s+prices?\b|\bprices?\s+of\b|\bcrypto\b|\bbitcoin\b|\bethereum\b|"
    r"\b(?:latest|today'?s|breaking)\s+news\b|\bheadlines\b|"
    r"\bwho\s+won\b|\bfinal\s+score\b|"
    r"https?://|\bwww\.\w", re.I)
_WEB_TOOLS = ["get_stock_price", "get_weather", "web_search", "web_fetch"]

# What a request that matched NO rule at all can still reach.
#
# The ambiguous fallback used to offer the entire registry. Real traffic says it
# is almost never a novel machine action — from the debug exports, every prompt
# that landed here was a conversational follow-up ("send it", "what?", "anything
# from earlier today?", "go find it"). What those need is the user's own data,
# their remembered facts, and an escape hatch; not 55 schemas.
#
# `run_shell` IS the escape hatch and is deliberately included: it is the one
# tool that can reach anything the rest of this list can't, and it is
# confirm-gated, so the user sees it before it runs. `remember` is here because
# the system prompt requires saving facts the user reveals in passing, which can
# happen in any conversation. Genuinely destructive or specialised tools
# (send_email, create_tool, …) are NOT here — every one of them has
# its own rule, and a prompt that matched no rule has not asked for them.
_CORE_TOOLS = ["get_upcoming", "search_notes", "summarize_emails", "summarize_messages",
               "recall", "remember",
               "lookup_contact", "list_contacts", "search_browser_history",
               "get_stock_price", "get_weather", "web_search", "web_fetch", "use_skill", "run_shell"]


def _core_tools() -> list[str]:
    """_CORE_TOOLS plus every tool contributed by an installed skill.

    Skill tools have to be added at ROUTE TIME, not baked into the constant:
    the user installs and removes skills at runtime, and — importantly — a
    skill's tool is directly callable. `use_skill` only returns the skill's
    written instructions; a skill that declares a tool (see
    skills/tools.register_skill_tools, category="skill_tool") is invoked by
    calling that tool by name.

    So a static core silently broke skill invocation: "count the vowels in
    banana" matches no rule, lands here, and `count_vowels` would not be on the
    table — the loop's allowed_names check would reject the model's perfectly
    correct call and tell the user the action isn't available. Derived from the
    registry by category rather than from a private list in the skills module,
    so it stays right without a second place to update.
    """
    from service.tools.registry import REGISTRY, is_tool_routable

    return [*_CORE_TOOLS,
            *(n for n, t in REGISTRY.items()
              if t.category == "skill_tool" and is_tool_routable(n))]


_OUTBOUND_CHANNEL_CORE = frozenset({"lookup_contact", "send_message", "send_email"})
_CONTINUED_EFFECT_TOOLS = frozenset({
    "send_email", "send_message", "reply_to_email", "forward_email", "schedule_send",
    "draft_email", "draft_message", "lookup_contact", "clear_reminders", "clear_past_reminders",
    "forget", "send_chat"})


_RETRY_RE = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|please|pls|just)\W+)*(?:try\s+(?:it\s+)?again|retry|re-?send(?:\s+it)?|"
    r"send\s+it\s+again|do\s+it\s+again|again|one\s+more\s+time)\b", re.I)
# An imperative outbound REQUEST ("email jane@x.com saying hi", "can you text
# Sam"), not a channel noun ("check my email").
_OUTBOUND_REQUEST_RE = re.compile(
    r"^\W*(?:(?:please|pls|ok(?:ay)?|can\s+you|could\s+you|would\s+you)\W+)*"
    r"(?:send|e-?mail|text|message|reply|respond|forward|call|tell|let\s+\S+\s+know)\b|"
    r"\bsend\b", re.I)


def _continues_effect_turn(last_user: str | None, last_tools: str | None,
                           text: str = "") -> bool:
    """Whether this turn may continue an outbound/delete turn ("try again",
    "Bob as well") — retrieval then keeps those tools available."""
    # The previous turn's TOOLS first: "check my email" names a channel but
    # continued nothing outbound.
    names = {n for n in re.split(r"[\s,]+", last_tools or "") if n}
    if names & _CONTINUED_EFFECT_TOOLS:
        return True
    # A hard-failed or unknown-outcome send records no tool digest. A retry
    # of a previous user turn that ASKED to send keeps the send tools
    # (re-QA of PR #159, N13).
    return bool(text and _RETRY_RE.search(text) and last_user
                and _OUTBOUND_REQUEST_RE.search(mask_quoted(last_user)))


async def _semantic_core(text: str, *, context_open: bool = False) -> list[str]:
    """The tool subset for a request that matched no rule — retrieved from the
    whole registry by the configured lexical/embedding/reranker provider, with
    `_core_tools()` as the exception/empty-result safety net. The packaged
    default is lexical; optional provider failures also fall back to lexical.

    Write intent comes from `has_write_intent` — the same test the domain routes
    use — rather than a second copy living in the retrieval layer. That matters
    because a subset built from a read-only reading of a request that was
    actually a send silently loses the send tool, and the model then reasons
    correctly toward an action it has no way to perform.
    """
    writing = has_write_intent(text)
    provider = "lexical"
    try:
        provider = str((models_config().get("tool_retrieval") or {}).get(
            "provider", "embedding")).lower()
        if provider == "reranker":
            from service.router import reranker
            names = await reranker.candidates(text, writing=writing, context_open=context_open)
        elif provider == "lexical":
            from service.router import reranker
            names = reranker.lexical_candidates(text, writing=writing, context_open=context_open)
        else:
            from service.router import semantic
            names = await semantic.candidates(text, writing=writing, context_open=context_open)
    except Exception:  # noqa: BLE001 — retrieval must never break the turn
        names = []
    if not names:
        if provider == "lexical":
            return _core_tools()
        from service.router import reranker
        try:
            names = reranker.lexical_candidates(text, writing=writing, context_open=context_open)
        except Exception:
            return _core_tools()
        if not names:
            return _core_tools()
    # Fail toward availability: a request that may be addressed to someone
    # keeps the basic channel tools even when lexical ranking missed them
    # ("congratulate Priya on the promotion", "get back to Jane").
    from service.router.semantic import outbound_intent
    if (context_open or outbound_intent(text)) and not set(names) & _OUTBOUND_CHANNEL_CORE:
        names = sorted(set(names) | _OUTBOUND_CHANNEL_CORE)
    # Skill tools are NOT force-appended here, unlike in _core_tools().
    #
    # That append exists because a STATIC list structurally cannot reach a tool
    # registered at runtime. Retrieval has no such problem — skill tools are in
    # REGISTRY, so they are in the index, and `is_stale()` picks up ones
    # installed mid-session. Carrying the append over would have re-created the
    # precise failure the 2026-08-18 diagnosis named: `ascii_art_generator`,
    # `business_days_between`, `count_vowels` and `human_shape` sitting in every
    # ambiguous route, "noise competing for the model's attention against tools
    # that actually matter" — except now in EVERY retrieved menu rather than one.
    #
    # A skill that embeds poorly is reachable anyway: `use_skill` and `run_shell`
    # both survive, and a skill can carry its own aliases like any other tool.
    return names


async def _compound_route(text: str, *, clauses: tuple[str, ...] | None = None,
                          web_request: _WebRequest | None = None,
                          strict_reminder: bool = False) -> RouteDecision | None:
    """Route each explicit action independently, then merge a compact menu.

    Whole-request retrieval lets the most verbose clause dominate and silently
    drops the other actions. Merging every domain route has the opposite
    failure: five clauses can expose 50-80 tools, including unrelated writes.
    This keeps each clause's structural contract and only its strongest few
    candidates. Router-direct calls intentionally become obligations instead
    of being pre-executed: later clauses may depend on earlier results, and the
    agent loop is where ordering and ordinary permission checks are enforced.
    """
    from service.router.reranker import _action_clauses, lexical_rank
    from service.tools.registry import REGISTRY, is_tool_routable

    mutating_categories = frozenset({
        "assistant_write", "calendar_write", "email_draft", "email_send",
        "email_triage", "fs_delete", "fs_write", "messages_draft",
        "messages_send", "messages_write", "network_active", "network_write",
        "notes_write", "scheduled_send", "shell", "system_write",
        "timer_write", "tool_authoring", "chats_send", "browser_action",
        "screen_control",
    })
    broad_action = re.compile(
        r"\b(?:add|append|archive|cancel|clear|complete|copy|create|delete|"
        r"draft|edit|encrypt|forget|forward|install|log|move|pause|play|"
        r"remove|rename|run|save|schedule|send|set|start|stop|store|toggle|"
        r"uninstall|update|write)\b", re.I)

    clauses = _action_clauses(text) if clauses is None else clauses
    if len(clauses) < 2:
        return None
    strict_decisions = []
    if strict_reminder:
        strict_decisions = [_complete_reminder_clause(clause) for clause in clauses]
        if not all(strict_decisions):
            return None
        # The loop's groups identify tool names, not separate invocations.
        # Two reminders (or two sends) cannot share one satisfied obligation.
        seen: set[str] = set()
        for child in strict_decisions:
            names = set(child.tool_subset or ())
            if seen.intersection(names):
                return None
            seen.update(names)

    clause_decisions: list[tuple[str, RouteDecision, bool]] = []
    confident_actions = 0
    for index, clause in enumerate(clauses):
        parsed_clause = next((item for item in web_request.continuations if item.text == clause), None) if web_request else None
        if web_request and web_request.allowed and clause == web_request.source:
            request = web_request.source_request()
        elif parsed_clause:
            request = web_request.continuation_request(parsed_clause)
        elif web_request and web_request.allowed and web_request.delivery and clause == web_request.delivery.text:
            request = web_request
        else:
            request = _classify_web_request(clause)
        if strict_reminder:
            decision = strict_decisions[index]
        elif web_request and web_request.allowed and web_request.delivery and clause == web_request.delivery.text:
            request = web_request
            decision = _public_delivery_decision(web_request)
        elif request.allowed and not request.write_intent:
            decision = _direct_web_search(request.query, "public source in compound request")
        elif web_request and web_request.allowed and parsed_clause and parsed_clause.action == "create_note":
            decision = _mk_scoped(["create_note"], "save public findings as a new note", light=False)
            decision.required_tool_groups = (frozenset({"create_note"}),)
        else:
            decision = _compound_device_write(clause) or rule_route(clause, web_request=request)
        matched_rule = decision is not None
        if decision is not None and decision.needs_tools:
            confident_actions += 1
        elif decision is not None:
            # A conversational or coding-only sentence is not an action merely
            # because it appeared beside one in a multi-sentence prompt.
            continue
        else:
            decision = _mk(
                "agent", tools=True, expect_tool_first=True, source="compound",
                reason="explicit task-list clause -> retrieved tools")
        if decision.tool_subset is None:
            decision.tool_subset = await _semantic_core(clause)
        finalized = decision if strict_reminder or request.allowed else _finalize(decision, clause, web_request=request)
        clause_decisions.append((clause, finalized, matched_rule))

    # Avoid turning ordinary multi-sentence prose into a forced tool workflow.
    # Real task lists have several independently recognizable actions even when
    # one or two clauses use novel skill vocabulary.
    explicit_list = bool(
        re.search(r"\b(?:please\s+do\s+these\s+in\s+this\s+order|"
                  r"for\s+these\s+tasks|i\s+have\s+a\s+few\s+things)\b|"
                  r";\s*(?:then|after\s+that|next)\b", text, re.I))
    minimum_confident = 0 if explicit_list or len(clauses) >= 4 else 2
    if confident_actions < minimum_confident or len(clause_decisions) < 2:
        return None

    merged_tools: list[str] = []
    groups: list[frozenset[str]] = []
    conditionals: list[tuple[str, str, str, object]] = []
    clarify_channel = False
    clarify_target = False

    def add_tool(name: str) -> None:
        if is_tool_routable(name) and name not in merged_tools:
            merged_tools.append(name)

    for clause, decision, matched_rule in clause_decisions:
        forbidden = set(decision.forbidden_tools)
        frozen_source = bool(web_request and web_request.allowed and clause == web_request.source)
        reply_analysis = bool(re.search(r"\bwho\s+(?:may|might|could)\s+need\s+a\s+reply\b",
                                        clause, re.I))
        clause_writes = not frozen_source and ((has_write_intent(clause) and not reply_analysis)
                         or _compound_device_write(clause) is not None
                         or bool(broad_action.search(clause)))

        def permitted(name: str) -> bool:
            tool = REGISTRY.get(name)
            return bool(tool and not tool.unavailable_reason
                        and (clause_writes or tool.category not in mutating_categories))

        ranked = [name for name in ([] if frozen_source else lexical_rank(clause))
                  if name in REGISTRY and name not in forbidden and permitted(name)]

        # Powerful escape hatches belong in a clause menu only when that clause
        # names them; lexical neighborhood alone must never arm them.
        explicit_shell = bool(re.search(r"\b(?:shell|terminal|command|script)\b", clause, re.I))
        explicit_applescript = bool(re.search(r"\bapple\s*script\b", clause, re.I))
        explicit_create = bool(CREATE_TOOL_RE.search(clause))
        ranked = [name for name in ranked
                  if (name != "run_shell" or explicit_shell)
                  and (name != "run_applescript" or explicit_applescript)
                  and (name != "create_tool" or explicit_create)]

        exact_groups = [frozenset(n for n in group if n not in forbidden)
                        for group in decision.required_tool_groups]
        exact_groups = [group for group in exact_groups if group]
        exact_names = [name for name, _ in decision.direct_calls
                       if name not in forbidden]
        if decision.force_first_tool and decision.force_first_tool not in forbidden:
            exact_names.append(decision.force_first_tool)

        pool = [name for name in (decision.tool_subset or [])
                if name in REGISTRY and name not in forbidden and permitted(name)]
        if exact_groups or exact_names:
            candidates = list(dict.fromkeys(
                exact_names + [name for group in exact_groups for name in group]))
        else:
            # Preserve a naturally tiny route. For a broad domain route, keep
            # its two best lexical members and the global top three.
            route_ranked = [name for name in ranked if name in pool]
            candidates = (pool if len(pool) <= 5 else route_ranked[:5])
            # An unresolved clause needs global lexical recovery. A rule-scoped
            # clause does not: adding tools outside its domain is how a pure
            # Messages read acquired send_message in the first implementation.
            if not matched_rule:
                candidates = list(dict.fromkeys(candidates + ranked[:3]))

        if not candidates:
            continue
        for name in candidates:
            add_tool(name)

        if exact_groups:
            groups.extend(exact_groups)
        for name in dict.fromkeys(exact_names):
            if not any(name in group for group in exact_groups):
                groups.append(frozenset({name}))
        if not exact_groups and not exact_names:
            groups.append(frozenset(candidates))

        conditionals.extend(decision.conditional_tools)
        clarify_channel = clarify_channel or decision.clarify_channel
        clarify_target = clarify_target or decision.clarify_target

    if len(groups) < 2 or not merged_tools:
        return None

    merged = _mk_scoped(
        merged_tools,
        f"explicit compound request -> {len(clause_decisions)} clause routes, "
        f"{len(merged_tools)} tools",
        expect=True, light=False, multi=True,
        clarify_channel=clarify_channel, clarify_target=clarify_target,
    )
    merged.required_tool_groups = tuple(groups)
    merged.conditional_tools = tuple(dict.fromkeys(conditionals))
    if strict_reminder:
        # Each child's complete grammar already owns its tools and arguments.
        # Finalizing the original text again reinterprets future title verbs
        # (e.g. 'reply to Dan tomorrow') as present outbound authorization.
        merged.reminder_action = "create"
        for _, child, _ in clause_decisions:
            for name, args in child.direct_calls:
                merged.tool_argument_bindings[name] = dict(args)
            merged.tool_argument_bindings.update(child.tool_argument_bindings)
        if any("_recipient_lookup" in fixed for fixed in merged.tool_argument_bindings.values()):
            # Contact identity is a prerequisite even when the independent
            # reminder was authored first. Never create it before resolving
            # whether the named outbound companion has a usable destination.
            merged.required_tool_groups = tuple(
                group for group in groups if "lookup_contact" in group) + tuple(
                group for group in groups if "lookup_contact" not in group)
            merged.force_first_tool = "lookup_contact"
        writes = {name for name in merged_tools if REGISTRY[name].category in mutating_categories}
        if len(writes) == 1:
            # Preserve an existing complete write's selection hint beside
            # independent reads; never choose one of several distinct effects.
            merged.force_first_tool = next((child.force_first_tool
                for _, child, _ in clause_decisions if child.force_first_tool in writes), None)
        merged.forbidden_tools = frozenset().union(*(
            child.forbidden_tools for _, child, _ in clause_decisions)) - set(merged_tools)
        return _pin_web_decision(merged) if web_request and web_request.opted_out else merged
    if web_request and web_request.allowed:
        # Finalize local effects only on their own clause. The original public
        # query must never re-enter generic effect recognition at this boundary.
        for _, child, _ in clause_decisions:
            for name, args in child.direct_calls:
                merged.tool_argument_bindings[name] = dict(args)
            merged.tool_argument_bindings.update(child.tool_argument_bindings)
        merged.forbidden_tools = frozenset().union(*(
            child.forbidden_tools for _, child, _ in clause_decisions)) - set(merged_tools)
        return _pin_web_decision(merged)
    return _finalize(merged, text, web_request=web_request)


_TODO_LIST_NOUN_RE = re.compile(
    r"\b(?:to-?\s?do|todo)\s*list\b|\bchecklist\b", re.I)


_HARBOR_SURFACE_RE = re.compile(r"\b(?:in|inside|on|within)\s+harbor\b", re.I)
_TODO_EXTERNAL_SURFACE_RE = re.compile(
    r"\b(?:in|inside|on|to|using)\s+(?:(?:my|the)\s+)?(?:apple\s+)?"
    r"(?:notes?|reminders?|cal[ae]ndar|schedule|agenda)\b", re.I)
_TODO_CALENDAR_SOURCE_RE = re.compile(
    r"\b(?:from|based\s+on|using)\s+(?:(?:my|the)\s+)?(?:apple\s+)?"
    r"(?:cal[ae]ndar|schedule|agenda)\b", re.I)
_TODO_REMINDER_SOURCE_RE = re.compile(
    r"\b(?:from|based\s+on|using)\s+(?:(?:my|the)\s+)?(?:apple\s+)?reminders?\b", re.I)
_TODO_SOURCE_RE = re.compile(
    r"\b(?P<negated>not\s+)?(?P<relation>from|using|based\s+on)\s+"
    r"(?:(?:my|the)\s+)?(?:apple\s+)?"
    r"(?P<domain>cal[ae]ndar|schedule|agenda|reminders?)\b", re.I)
_TODO_DESTINATION_RE = re.compile(
    r"(?<!based )\b(?P<negated>not\s+)?(?:in|inside|on|to)\s+"
    r"(?:(?:my|the)\s+)?(?:apple\s+)?"
    r"(?P<domain>harbor|notes?|reminders?|cal[ae]ndar|schedule|agenda)\b", re.I)
_TODO_REMINDER_DESTINATION_RE = re.compile(
    r"\b(?:in|inside|on|to)\s+(?:(?:my|the)\s+)?(?:apple\s+)?reminders?\b", re.I)


# "what's new / anything I missed / catch me up" — a RECENCY question, answered
# by get_recent_activity's cross-app feed (see tools/recent_tools).
#
# Deliberately distinct from _TODO_RE above, and checked AFTER it, because the
# two look similar and mean opposite things: a to-do question asks what is still
# OUTSTANDING (forward-looking, needs all four sources merged and reasoned over),
# while this asks what has CHANGED (backward-looking, answered by one cheap
# no-model read). Anchored on new/latest/missed/updates rather than on bare
# "anything", which _TODO_RE legitimately claims ("anything I need to do").
_RECENT_RE = re.compile(
    r"\bwhat'?s\s+new\b|"
    r"\banything\s+new\b|"
    r"\bwhat'?s\s+(?:the\s+)?latest\b|"
    r"\bcatch\s+me\s+up\b|"
    r"\bfill\s+me\s+in\b|"
    r"\banything\s+i\s+missed\b|\bdid\s+i\s+miss\b|"
    r"\bany\s+updates?\b|"
    r"\banything\s+happen(?:ed)?\b|"
    r"\bwhat\s+happened\s+(?:while|since)\b|"
    # VERIFIED FAILURE 2026-08-18: "what have I been up to lately" is the same
    # cross-app recency question in different words and matched none of the
    # patterns above, so it fell to the unscoped 44-tool route and called
    # nothing at all. "what I've been doing" is the same shape without "up to".
    r"\bwhat\s+(?:have\s+)?i(?:'ve|\s+have)?\s+been\s+(?:up\s+to|doing)\b", re.I)

# A recency question already starts from get_recent_activity, the cross-app
# feed. Its drill-down readers stay the core digests: view_emails and
# view_messages would repeat summarize_emails / summarize_messages, and
# triage_inbox ranks what matters rather than what changed.
_RECENCY_SOURCES = ["get_recent_activity", *_CORE_SOURCES]


# VERIFIED FAILURE 2026-08-24 (debug export 18:22): "delete my reminders
# for today" became clear_past_reminders(query="today")—a time scope treated
# as title text—and "clear all of my reminders" used the past-due-only tool.
_BULK_REMINDER_CLEAR_RE = re.compile(
    r"\b(?:delete|clear|remove)\s+(?:"
    r"all\s+(?:of\s+)?(?:my\s+)?reminders?|my\s+reminders)\b|"
    r"\b(?:delete|clear|remove)\s+(?:(?:all|my)\s+)?reminders?\s+"
    r"(?:for\s+|due\s+)?(?:today|tomorrow)\b", re.I)


# Interrogative info-seeking phrasings that imply "show me the contents of X" or
# "check for new Y" but contain no recognized action VERB at all — "what's in
# my downloads folder", "any new messages" — so they were silently falling
# through _wants_tools (which requires ACTION_VERB_RE + SYSTEM_NOUN_RE) to the
# ambiguous LLM classifier, which then guessed needs_tools=False for genuinely
# tool-needing requests. Found via a live 20-prompt reliability test: every
# failure had this exact shape (interrogative, no verb, LLM classifier said
# general/no-tools).
INFO_QUERY_RE = re.compile(
    r"\bwhat(?:'s| is)\s+in\b|\bany\s+new\b|\bis\s+there\s+anything\b", re.I)

# A DELIBERATELY NARROWER noun-gate than SYSTEM_NOUN_RE for INFO_QUERY_RE.
# SYSTEM_NOUN_RE's abstract catch-alls ("project", "code", "class") are fine
# paired with an explicit verb (ACTION_VERB_RE), but paired with just a bare
# interrogative they false-positive on ordinary brainstorming — "any new ideas
# for the project" was getting FORCED into tool_choice="required" (via
# expect_tool_first), found nothing sensible to call, and refused outright
# instead of just answering. Concrete data locations only here.
_INFO_QUERY_NOUN_RE = re.compile(
    r"\b(files?|folders?|downloads?|desktop|documents?|inbox|mail|"
    r"messages?|imessages?|texts?|emails?|cal[ae]ndar|schedule|screen|"
    r"reminders?|events?|meetings?|appointments?)\b", re.I)

# Confirming an action the ASSISTANT just offered ("Let me know if you'd like
# me to run it" -> user: "yes please" / "go ahead") is a distinct pattern from
# idle chit-chat, even though the words overlap with TRIVIAL_RE (yes/sure/ok).
# Neither rule_route nor the classifier has conversation memory on its own, so
# without this check "go ahead" looks like nothing actionable and gets routed
# to the tool-less fast model — exactly the "have to be very literal" bug.
# Checked with the last ASSISTANT reply, not the current prompt alone.
CONFIRMATION_RE = re.compile(
    r"^(yes|yeah|yep|yup|sure|ok|okay|please|go ahead|do it|do that|"
    r"sounds good|please do|please do (?:it|that|so)|go for it|"
    r"(?:yes,?\s*)?(?:please\s*)?(?:go ahead|do it|proceed))\b", re.I)

OFFER_RE = re.compile(
    r"\b(?:would you like|do you want|should i|shall i|let me know if|"
    r"want me to|let me know|i can (?:go ahead and|also)?\s*(?:run|execute|"
    r"apply|save|create|write|delete|open|install)|"
    r"say the word|just say|ready when you are)\b", re.I)

# A fenced code block in the assistant's last reply is a STRONGER and more
# reliable signal than OFFER_RE: whether or not the model happened to add a
# "want me to run it?" line is non-deterministic (LLM phrasing varies run to
# run — verified empirically: the exact same request sometimes offers, some-
# times doesn't), but if code was just shown, "go ahead"/"do it" overwhelmingly
# means "now write/run that", regardless of exact wording.
CODE_BLOCK_RE = re.compile(r"```")


def confirms_offered_action(text: str, last_assistant: str | None) -> bool:
    """True if `text` looks like a short yes/go-ahead AND the assistant's last
    reply plausibly offered (or produced something implying) an action the
    user could now be confirming."""
    if not last_assistant or len(text.split()) > 6:
        return False
    if not CONFIRMATION_RE.match(text.strip()):
        return False
    return bool(OFFER_RE.search(last_assistant)) or bool(CODE_BLOCK_RE.search(last_assistant))


# Positively trivial — greetings, thanks, acknowledgements. fast/the summarizer is now
# OPT-IN (this list), not a catch-all length rule; a prompt that fails to match
# falls through to the agent model, never silently to the tool-less fast model.
# One optional trailing word is allowed so "hello there" / "thanks bud" still
# count, but a real command ("delete my files" = verb+object) exceeds it and is
# already siphoned to the tool path above regardless.
TRIVIAL_RE = re.compile(
    r"^(hi|hey|hello|yo|sup|howdy|hiya|thanks|thank you|thx|ty|appreciate it|"
    r"ok|okay|k|kk|cool|nice|sweet|perfect|great|awesome|got it|gotcha|noted|"
    r"good (?:morning|afternoon|evening|night)|"
    r"how(?:'?s it going| are you| goes it)|what'?s up|nvm|never ?mind|"
    r"lol|haha|lmao|yes|no|yep|nope|yup|sure|alright|fine|"
    r"sounds good|fair enough)\b(?:\s+\w+){0,2}[\s!.?]*$", re.I)


# Names a filesystem destination — the signal that separates "write me some
# code" from "write me some code AND put it somewhere". Deliberately
# verb-agnostic: enumerating every save-synonym (save/leave/put/place/drop/
# store/stick/keep...) is a losing game, since there's always another one.
# Naming a location is the much smaller, more reliable tell.
LOCATION_RE = re.compile(
    r"\b(downloads?|desktop|documents?|folder|directory|home directory|"
    r"my (?:mac|computer|files?))\b|"
    r"(?:^|\s)~[/\\]|(?:^|\s)/(?:[\w.-]+/)*[\w.-]+", re.I)

REASON_RE = re.compile(
    r"\b(why|prove|calculate|solve|derive|plan|strateg|compare|analy[sz]e|"
    r"reason|step by step|figure out|trade-?offs?|pros and cons|explain how|"
    r"what would happen if|equation|theorem|probability)\b", re.I)

# Genuinely hard reasoning that's worth paying reasoning_effort=medium for.
# Everything else in REASON_RE goes to the fast generalist instead.
HARD_REASON_RE = re.compile(
    r"\b(prove|proof|derive|derivation|theorem|lemma|rigorous|formal(?:ly)?|"
    r"optimi[sz]e|time complexity|space complexity|big-?o|asymptotic|"
    r"integral|derivative|differential|matrix|eigen|calculus|"
    r"step by step|show that|think (?:hard|carefully|deeply|through)|"
    r"olympiad|aime|imo|combinatoric|number theory|multi-?step|"
    r"prove that|optimal strategy|edge cases)\b", re.I)


def _wants_tools(t: str) -> bool:
    """Fail-safe tool-intent detection (see the regex block above)."""
    if STRONG_ACTION_RE.search(t):
        return True
    if ACTION_VERB_RE.search(t) and SYSTEM_NOUN_RE.search(t):
        return True
    # Interrogative phrasings ("what's in my downloads", "any new messages")
    # imply the same tool intent as a verb-based request but contain no verb
    # for ACTION_VERB_RE to match — gated on the NARROWER concrete-noun set,
    # not full SYSTEM_NOUN_RE (see _INFO_QUERY_NOUN_RE's comment for why).
    return bool(INFO_QUERY_RE.search(t) and _INFO_QUERY_NOUN_RE.search(t))


_UNRELATED_PRIVATE_READ_TOOLS = frozenset({
    "search_notes", "recall", "remember", "view_emails", "get_upcoming",
    "view_messages", "summarize_messages",
    "search_conversations", "search_browser_history", "summarize_emails",
    "scan_subscriptions", "triage_inbox", "web_search",
    "web_fetch", "http_request", "run_shell",
})


def _verified_private_read(calls: list[tuple[str, dict]], reason: str,
                           resolved_request: str, *,
                           extra_forbidden: frozenset[str] = frozenset()) -> RouteDecision:
    """Build a bounded private read that cannot fan out after a no-match."""
    decision = _mk_direct(calls, reason)
    names = [name for name, _ in calls]
    # Every direct call still executes in order. One any-of group makes an
    # all-empty batch terminal while allowing a partial verified source to be
    # narrated without treating the other source's no-match as a hard failure.
    decision.required_tool_groups = (frozenset(names),)
    decision.tool_argument_bindings = {name: dict(args) for name, args in calls}
    decision.forbidden_tools = (_UNRELATED_PRIVATE_READ_TOOLS | extra_forbidden) - set(names)
    decision.multi_round = len(calls) > 1
    decision.narration_after = frozenset(names)
    decision.verified_results_only = True
    decision.strict_read_limits = {name: names.count(name) for name in set(names)}
    decision.resolved_request = (
        resolved_request + " Report only verified matching tool results. If no matching "
        "result is returned, say so without substituting unrelated private records."
    )
    return decision


def _topical_mail_decision(contract: _TopicalMailContract) -> RouteDecision:
    """Own every positive execution field; literal data never enters inference
    of obligations in the generic finalizer. The outer negative guard still
    runs against the original request and can only restrict this capability.
    """
    from service.tools.registry import REGISTRY, is_tool_routable
    permitted = ({"view_emails"} if contract.state != "denied"
                 and "view_emails" not in contract.forbidden
                 and is_tool_routable("view_emails") else set())
    if contract.state == "complete" and permitted:
        decision = _verified_private_read(
            [("view_emails", contract.arguments())],
            "complete topical Mail contract", contract.original)
    else:
        decision = _mk_scoped(sorted(permitted), "topical Mail scope needs clarification",
                              expect=False, multi=True)
        if not permitted:
            decision.needs_tools = False
            decision.reason = "topical Mail source excluded or unavailable; clarify without a read"
        decision.verified_results_only = True
    # Constructors create fresh decisions with no unrelated bindings, flags,
    # groups or conditions. Cap registered calls as well as offered schemas.
    decision.tool_subset = sorted(permitted)
    decision.forbidden_tools = frozenset(set(REGISTRY) - permitted) | contract.forbidden
    decision.resolved_request = contract.original
    decision._topical_mail_owner = contract
    return decision


def _strict_private_read_decision(text: str, *, last_user: str | None = None,
                                  recent_users: list[str] | None = None) -> RouteDecision | None:
    topical = _topical_mail_contract(text)
    if topical.state != "unrecognized":
        return _topical_mail_decision(topical)
    source, policy_forbidden = _private_read_policy(text)
    from service.router.web_request import tomorrow_study_request
    if study := tomorrow_study_request(source):
        from service.tools.registry import REGISTRY
        forbidden = frozenset(REGISTRY) - {"find_free_time"}
        if "get_upcoming" in policy_forbidden:
            decision = _mk("fast", reason="study availability source explicitly denied")
            decision.tool_subset = []
            decision.forbidden_tools = frozenset(REGISTRY)
            decision.verified_results_only = True
            decision.resolved_request = "Calendar was excluded, so no study availability was checked."
            return decision
        minutes, topic = study
        previous = tomorrow_study_request(last_user or (recent_users[-1] if recent_users else None))
        if minutes is None and previous:
            minutes = previous[0]
        minutes = minutes or 30
        from datetime import datetime
        from service.tools.timeranges import resolve_span
        start, _, _ = resolve_span("tomorrow")
        target = datetime.fromtimestamp(start)
        return _verified_private_read(
            [("find_free_time", {"period": target.strftime("%Y-%m-%d"), "minutes": minutes})],
            "tomorrow study -> exact local day and duration-specific candidates",
            f"Tomorrow is {target:%A, %Y-%m-%d}. Suggest a {minutes}-minute candidate "
            f"for {topic!r} only from the verified availability on that date. "
            "This is a lookup: no Calendar event or reminder has been created. "
            "Preserve the tool's absolute weekday/date and exact candidate endpoints. "
            "Explain any missing-source or assumed-duration limitation. If offering "
            "a preparation reminder, include the candidate's absolute date; never claim creation.",
            extra_forbidden=forbidden | policy_forbidden,
        )
    if weekly := _weekly_personal_topic_args(source):
        topic, period = weekly
        email_args = {"query": topic, "count": 10, "strict_match": True}
        calendar_args = {"period": period, "calendar_only": True, "query": topic}
        calls = []
        if "view_emails" not in policy_forbidden:
            calls.append(("view_emails", email_args))
        if "get_upcoming" not in policy_forbidden:
            calls.append(("get_upcoming", calendar_args))
        if not calls:
            decision = _mk("fast", reason="all strict weekly sources explicitly denied")
            decision.tool_subset = []
            decision.forbidden_tools = _UNRELATED_PRIVATE_READ_TOOLS | policy_forbidden
            decision.verified_results_only = True
            decision.resolved_request = "Email and Calendar were excluded, so no private source was searched."
            return decision
        return _verified_private_read(
            calls,
            "named weekly personal topic -> strict email plus calendar search",
            f"Check email and Calendar for {topic!r} during {period}.",
            extra_forbidden=policy_forbidden,
        )
    if _TOMORROW_TODO_RE.fullmatch(source.strip()):
        calls = [("get_upcoming", {"period": "tomorrow"}),
                 ("summarize_messages", {}), ("summarize_emails", {}),
                 ("search_notes", {})]
        calls = [(name, args) for name, args in calls if name not in policy_forbidden]
        if not calls:
            decision = _mk("fast", reason="all tomorrow task sources explicitly denied")
            decision.tool_subset = []
            decision.forbidden_tools = _UNRELATED_PRIVATE_READ_TOOLS | policy_forbidden
            decision.verified_results_only = True
            decision.resolved_request = "All requested sources were excluded, so no private source was searched."
            return decision
        return _verified_private_read(
            calls,
            "tomorrow tasks -> exact day plus current commitment sources",
            f"Tomorrow is {_tomorrow_target_day()}. List only tasks or commitments "
            "explicitly due on that target day. Calendar and Reminders use tomorrow's "
            "exact window; recent Messages, email and Notes may contain obligations "
            "received or written earlier. Their receipt dates are not due dates. "
            "Do not turn unrelated or undated records into tomorrow's plans. "
            "Name any unavailable or excluded source and explain limited coverage; "
            "an empty Calendar does not mean all sources have no tasks.",
            extra_forbidden=policy_forbidden,
        )
    if calendar_args := _tomorrow_agenda_args(source):
        if "get_upcoming" in policy_forbidden:
            decision = _mk("fast", reason="strict calendar source explicitly denied")
            decision.tool_subset = []
            decision.forbidden_tools = _UNRELATED_PRIVATE_READ_TOOLS | policy_forbidden
            decision.verified_results_only = True
            decision.resolved_request = "Calendar was excluded, so no private source was searched."
            return decision
        return _verified_private_read(
            [("get_upcoming", calendar_args)],
            "tomorrow agenda spelling variant -> exact calendar day",
            f"Read the Calendar for tomorrow only. Target day: {_tomorrow_target_day()}.",
            extra_forbidden=policy_forbidden,
        )
    return None


# A bare follow-up fragment that only narrows the PREVIOUS query's SCOPE (a
# date/time window) but names no domain of its own: "from yesterday", "what
# about today", "and this morning". On its own it classifies as nothing and
# falls through to the the agent model default — the reported bug where, right after
# "what's on my email", typing "from yesterday" jumped to "Direct to OSS"
# instead of continuing the email read on the summarizer. Handled only when the prior
# turn actually used a light-read tool (see _fragment_continuation).
_FRAGMENT_RE = re.compile(
    r"^(?:and\s+|what\s+about\s+|how\s+about\s+|(?:what|any(?:thing)?)\s+from\s+|"
    r"from\s+|just\s+|only\s+)?"
    r"(?:yesterday|today|tonight|tomorrow|this\s+(?:morning|afternoon|evening|week)|"
    r"last\s+(?:week|night)|earlier(?:\s+today)?|so\s+far(?:\s+today)?|"
    r"this\s+past\s+week|the\s+past\s+(?:few\s+)?days?)\b[\s.?!]*$", re.I)

# Which light-read subset to reuse, keyed on a tool name that appears in the
# previous turn's tool_digest. Mirrors the subsets _domain_subset builds.
_TOOL_TO_LIGHT_SUBSET = {
    "summarize_emails": ["view_emails", "summarize_emails"],
    "view_emails": ["view_emails", "summarize_emails"],
    "summarize_messages": ["view_messages", "summarize_messages"],
    "view_messages": ["view_messages", "summarize_messages"],
    "search_conversations": ["search_conversations", "view_messages", "summarize_messages"],
    "get_upcoming": ["get_upcoming"],
    "search_notes": ["search_notes"],
}


# Domain for a WRITE tool, the counterpart to _TOOL_TO_LIGHT_SUBSET (which only
# covers reads). Needed because a turn that only wrote something — "remind me
# to X" calling add_reminder, with no get_upcoming alongside it — left
# _confirmation_subset/_write_continuation_subset with nothing to key off, even
# though the write tool itself says exactly which domain the turn was in.
_WRITE_TOOL_DOMAIN = {
    "add_reminder": "calendar", "update_reminder": "calendar",
    "add_calendar_event": "calendar", "cancel_event": "calendar",
    "clear_past_reminders": "calendar", "clear_reminders": "calendar",
    "send_message": "messages", "draft_message": "messages",
    "send_email": "email", "reply_to_email": "email", "draft_email": "email",
    "email_triage": "email",
    "create_note": "notes", "append_note": "notes", "delete_note": "notes",
}


def _domains_in(last_tools: str) -> list[str]:
    """Every domain touched by the previous turn, read OR write, in the order
    first seen. Shared by _confirmation_subset and _write_continuation_subset so
    the two can't drift on what counts as "the previous turn's domain"."""
    domains: list[str] = []
    for tool, sub in _TOOL_TO_LIGHT_SUBSET.items():
        if tool in last_tools:
            dom = ("messages" if ("messages" in tool or tool == "search_conversations") else
                   "email" if "email" in tool else
                   "calendar" if tool == "get_upcoming" else "notes")
            if dom not in domains:
                domains.append(dom)
    for tool, dom in _WRITE_TOOL_DOMAIN.items():
        if tool in last_tools and dom not in domains:
            domains.append(dom)
    return domains


# A request that continues a WRITE the previous turn just made, without
# repeating enough for any rule_route pattern to fire on its own — "set some
# more the day before it", "add another one", "do the same for Friday", "one
# more like that". Verified live 2026-08-10: exactly this phrasing, right after
# a turn that called add_reminder twice, fell through every rule to the
# ambiguous core-tools fallback — which does not include add_reminder/
# add_calendar_event at all — and the model told the user "I don't have the
# ability to create new calendar events or reminders with my available tools."
# That is false; the tool exists, it just wasn't offered. A capability the
# model has and denies having is worse than it asking a clarifying question,
# because the user has no way to tell the two apart.
_WRITE_CONTINUATION_RE = re.compile(
    r"\b(?:set|add|make|create)\s+(?:some\s+|a\s+few\s+)?more\b|"
    r"\b(?:set|add|make|create)\s+(?:one\s+more|another)\b|"
    r"\bone\s+more\b|"
    r"\banother\s+(?:reminder|event)\b|"
    r"\bthe\s+(?:day|night)\s+(?:before|after)\s+(?:it|that|those|the\s+other\s+one)\b|"
    r"\bsame\s+(?:thing\s+)?for\b|"
    r"\bdo\s+(?:that|it)\s+again\b|"
    r"\balso\s+(?:set|add|make|create)\b", re.I)


# An immediate date correction after creating a reminder is fully specified by
# the previous write plus one new day: "I mean today", "actually tomorrow",
# "make it today instead". Sending that fragment through semantic retrieval
# caused the reported failure: update_reminder did not exist, get_upcoming and
# remember were selected instead, and the model claimed an update no tool had
# performed. This path skips tool selection entirely and preserves the existing
# time of day in update_reminder itself.
_REMINDER_CORRECTION_RE = re.compile(
    r"^\s*(?:(?:i\s+mean|actually)\s*[,—-]?\s*|"
    r"(?:make|move)\s+(?:it|that|the\s+reminder)\s+(?:to\s+)?|"
    r"change\s+(?:it|that|the\s+reminder)\s+to\s+)?"
    r"(?P<day>today|tomorrow)"
    r"(?:\s+(?:instead|sorry))?\s*[.!]?\s*$", re.I)


def _reminder_correction_subset(text: str,
                                last_tools: str | None) -> RouteDecision | None:
    if not last_tools:
        return None
    prior = {name.strip() for name in last_tools.split(",")}
    if not ({"add_reminder", "update_reminder"} & prior):
        return None
    match = _REMINDER_CORRECTION_RE.match(text or "")
    if not match:
        return None
    day = match.group("day").lower()
    decision = _mk_direct(
        [("update_reminder", {"day": day})],
        f"corrects the reminder just created -> update_reminder ({day}, router-direct)",
        light=False)
    return decision


def _reminder_repair_subset(text: str, last_assistant: str | None,
                            last_tools: str | None) -> RouteDecision | None:
    """Repair a reminder after verification showed the wrong date."""
    if not last_assistant or "reminder" not in last_assistant.lower():
        return None
    prior = {name.strip() for name in (last_tools or "").split(",")}
    if not prior.intersection({"get_upcoming", "add_reminder", "update_reminder"}):
        return None
    complaint = re.search(
        r"\bstill\s+(?:set\s+)?for\s+(?:today|tomorrow|tommorow|tmrw?|tmrow)\b",
        text, re.I)
    fix = re.fullmatch(r"\s*(?:(?:ok(?:ay)?\s+)?so\s+)?fix\s+(?:it|that)?\s*[?!.]*\s*",
                       text, re.I)
    if not (complaint or fix):
        return None
    decision = _mk_scoped(
        ["get_upcoming", "update_reminder"],
        "repair the reminder date from conversation context",
        force="update_reminder", light=False, multi=True,
    )
    decision.required_tool_groups = (frozenset({"update_reminder"}),)
    decision.forbidden_tools = frozenset({"remember", "run_shell", "add_calendar_event"})
    return decision


def _notify_correction_subset(text: str,
                              last_tools: str | None) -> RouteDecision | None:
    """Interpret "I mean tell Mom" as an outbound correction, not a reminder."""
    if not last_tools or "add_reminder" not in last_tools:
        return None
    if not re.match(r"^\s*(?:i\s+mean|no[, ]*i\s+mean)\b", text, re.I):
        return None
    if not re.search(r"\b(?:tell|notify|let)\b.*\b(?:mom|dad|him|her|them|my\s+\w+)\b",
                     text, re.I):
        return None
    decision = _mk_scoped(
        ["view_messages", "summarize_messages", "view_emails", "summarize_emails",
         "lookup_contact"],
        "corrects reminder into an outbound notification; ask for channel",
        expect=False, light=False, clarify_channel=True,
    )
    decision.forbidden_tools = frozenset({"add_reminder", "forward_email"})
    return decision


def _offered_text_confirmation(text: str,
                               last_assistant: str | None) -> RouteDecision | None:
    """A short yes to an assistant offer that names text as the available path."""
    if not last_assistant or not CONFIRMATION_RE.match(text.strip()):
        return None
    if not re.search(r"\bi can\s+(?:send|text|message)\b[^.?!]{0,80}\b(?:text|message)\b",
                     last_assistant, re.I):
        return None
    return _mk_scoped(
        ["view_messages", "summarize_messages", "lookup_contact", "send_message"],
        "confirms the offered text-message action", force="send_message", light=False)


_OUTBOUND_FOLLOWUP_RE = re.compile(
    r"^\s*(?:(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|do it|do that|"
    r"please do|proceed)(?:\s+(?:please|now))?|(?:ok(?:ay)?\s+)?send\s+(?:it|that|them)|"
    r"(?:it'?s|its|they(?:'re| are))\s+(?:in|on)\s+(?:my\s+)?contacts?)\s*[.!]*\s*$",
    re.I)
_PHONE_NUMBER_RE = re.compile(
    r"(?<!\d)(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}(?!\d)")


def _outbound_sources(text: str, last_tools: str | None = None, *,
                      web_request: _WebRequest | None = None) -> list[str]:
    """Ordered source tools needed to construct an outbound report."""
    stock_sources, unresolved_notes = _stock_payload_source_plan(text)
    if unresolved_notes:
        return []
    if web_request and web_request.allowed:
        return ["web_search"]
    sources: list[str] = []
    if re.search(r"\b(?:calendar|calender|schedule|agenda|appointments?|"
                 r"upcoming\s+(?:events?|meetings?))\b", text, re.I):
        sources.append("get_upcoming")
    if re.search(r"\b(?:e-?mail|inbox)\s+(?:summary|summaries|digest|report)\b|"
                 r"\b(?:summary|summaries|digest|report)\s+(?:of|from)\s+"
                 r"(?:my\s+)?(?:e-?mails?|inbox)\b", text, re.I):
        sources.append("summarize_emails")
    sources.extend(stock_sources)

    # Follow-ups often replace the payload noun with "it"/"these". Tool
    # history is useful as a fallback for the source, but never for the action
    # or channel; those come from the user's request.
    if not sources and last_tools:
        prior = {n.strip() for n in last_tools.split(",")}
        for name in ("get_upcoming", "summarize_emails", "summarize_messages",
                     "get_stock_price"):
            if name in prior:
                sources.append(name)
    return list(dict.fromkeys(sources))


def _source_outbound_subset(text: str, *, last_user: str | None = None,
                            recent_users: list[str] | None = None,
                            last_assistant: str | None = None,
                            last_tools: str | None = None,
                            web_request: _WebRequest | None = None) -> RouteDecision | None:
    """Build a strict source -> recipient -> delivery workflow.

    This handles both a complete one-turn request and a short continuation.
    It deliberately re-runs the source on a confirmation turn: outbound fact
    grounding only trusts successful reads from the current turn, and a fresh
    read also prevents sending stale calendar, inbox, or market data.
    """
    current = text.strip()
    if authored_message_intent(current):
        # "text Dad telling him my schedule changed" writes prose. A source
        # word in it is the topic, not data to read and deliver, and forcing
        # the source tools first made the model send a data dump instead.
        return None
    if (_REPLY_INTENT_RE.search(current)
            and re.search(r":\s*\S|\b(?:say|saying|says|tell(?:ing)?\s+(?:them|him|her))\b", current, re.I)):
        # "answer the dentist's email: does the appointment run long?" dictates
        # the reply; "appointment" is its wording, not a report to fetch.
        return None
    prior_users = list(recent_users or ([] if last_user is None else [last_user]))
    if last_user and (not prior_users or prior_users[-1] != last_user):
        prior_users.append(last_user)
    prior_context = "\n".join(prior_users)
    channel_followup = bool(
        last_assistant and _ASKED_CHANNEL_RE.search(last_assistant)
        and _CHANNEL_ANSWER_RE.match(current))
    followup = bool(_OUTBOUND_FOLLOWUP_RE.match(current) or channel_followup)
    address_followup = bool(_EMAIL_ADDRESS_RE.search(current)
                            and re.search(r"\b(?:send|to|email)\b", current, re.I))
    if followup or address_followup:
        if not prior_context:
            return None
        # Anchor on the most recent user turn that actually named both a send
        # and a report source. This recovers a task across clarification turns
        # without merging an unrelated older calendar/email request into it.
        anchor = next((item for item in reversed(prior_users)
                       if (_COMPOSE_RE.search(item)
                           or SEND_MESSAGE_RE.search(item)
                           or SEND_EMAIL_RE.search(item))
                       and (_outbound_sources(item)
                            or _stock_payload_source_plan(item)[1])), prior_context)
        intent = f"{anchor}\n{current}"
        # A short assent only continues a send when the conversation really
        # offered one. This keeps ordinary "yes" after calendar/reminder
        # questions on their existing paths.
        if followup and not (_COMPOSE_RE.search(last_user or "")
                             or SEND_MESSAGE_RE.search(last_user or "")
                             or SEND_EMAIL_RE.search(last_user or "")
                             or re.search(r"\b(?:send|text|message|email)\b",
                                          last_assistant or "", re.I)):
            return None
    else:
        intent = current
        # Complete requests must name both a delivery action and a report-like
        # payload. Ordinary "text Mom hi" stays on the existing message path.
        if not ((web_request and web_request.delivery)
                or _COMPOSE_RE.search(current)
                or SEND_MESSAGE_RE.search(current)
                or SEND_EMAIL_RE.search(current)):
            return None

    sources = _outbound_sources(
        intent, last_tools if followup or address_followup else None,
        web_request=web_request)
    unresolved_notes = _stock_payload_source_plan(intent)[1]
    if not sources and not unresolved_notes:
        return None
    denied_notes = "search_notes" in sources and "search_notes" in _private_read_policy(intent)[1]
    if denied_notes or unresolved_notes:
        # A denied or unresolved explicit source cannot be replaced by quotes.
        # Clarify before either reading private content or grounding delivery.
        from service.tools.registry import REGISTRY
        decision = _mk("agent", reason="outbound Notes source is excluded or unresolved -> clarify")
        decision.tool_subset = []
        decision.forbidden_tools = frozenset(REGISTRY)
        decision.clarify_target = True
        decision.resolved_request = (
            "The requested report needs Notes, but reading Notes was excluded. "
            "Ask the user to provide the content or clarify the permitted source before sending."
            if denied_notes else
            "Notes is explicitly mentioned as a source, but its scope is unclear. "
            "Ask which content should come from Notes before reading or sending; do not substitute live quotes."
        )
        return decision
    channel = (_outbound_channel(current, web_request=web_request)
               or next((found for item in reversed(prior_users)
                        if (found := _outbound_channel(item)) is not None), None))
    has_address = bool(_EMAIL_ADDRESS_RE.search(intent))
    has_phone = bool(_PHONE_NUMBER_RE.search(intent))

    if channel is None:
        # Source and contact tools remain available, but there is no effect
        # tool to let the model silently choose a channel. Asking the user is
        # the only valid completion.
        decision = _mk_scoped(
            list(dict.fromkeys(sources + ["lookup_contact"])),
            "outbound report has no delivery channel -> ask text or email",
            expect=False, light=False, multi=True, clarify_channel=True)
        decision.forbidden_tools = frozenset(
            _CHANNEL_OUTBOUND_TOOLS | {"forward_email"})
        if "web_search" in sources:
            _bind_public_web_source(decision, web_request)
        return decision

    normalized_intent = _normalize_typos(intent)
    scheduled = bool(
        _SCHEDULE_ACTION_RE.search(normalized_intent)
        or re.search(r"\b(?:send|email|text|message)\b[^.?!]{0,120}"
                     r"\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)\b",
                     normalized_intent, re.I))
    self_delivery = bool(
        _SELF_SEND_RE.search(normalized_intent)
        or re.search(r"\b(?:to|via|through)\s+my\s+(?:e-?mail|inbox)\b",
                     normalized_intent, re.I))
    draft_only = bool(_DRAFT_ONLY_RE.search(normalized_intent) or self_delivery)
    if scheduled:
        effect = "schedule_send"
    elif draft_only:
        effect = "draft_message" if channel == "messages" else "draft_email"
    else:
        effect = "send_message" if channel == "messages" else "send_email"
    needs_contact = not self_delivery and not (
        has_phone if channel == "messages" else has_address)
    subset = list(sources)
    groups: list[frozenset[str]] = [frozenset({name}) for name in sources]
    if needs_contact:
        subset.append("lookup_contact")
        groups.append(frozenset({"lookup_contact"}))
    subset.append(effect)
    groups.append(frozenset({effect}))
    path = sources + (["lookup_contact"] if needs_contact else []) + [effect]
    decision = _mk_scoped(
        list(dict.fromkeys(subset)),
        f"grounded outbound report -> {' -> '.join(path)}",
        light=False, multi=True)
    decision.required_tool_groups = tuple(groups)
    if followup or address_followup:
        # main.py uses this as the current agent user message. Preserve the
        # anchored request's constraints when a bare channel answer resumes it.
        decision.resolved_request = intent
    decision.forbidden_tools = frozenset(
        (_CHANNEL_OUTBOUND_TOOLS | {"forward_email"}) - {effect})
    if "web_search" in sources:
        _bind_public_web_source(decision, web_request)
    return decision


# "move the first one to 4pm" / "cancel the second one" / "make it 5pm" right after
# Harbor LISTED calendar events or reminders. The previous turn was a READ, so the
# write-continuation rule (which inherits only from a previous write) never
# applied, and the request fell to semantic retrieval. Retrieval picked
# update_reminder for a calendar EVENT and the model called it seven times
# ("Nothing active matches reminder ..."). The previous result says which kind of
# item is on screen, so offer exactly the matching edit tools and nothing else.
_EDIT_VERB = (r"(?:move|push|shift|bump|reschedule|postpone|delay|change|update|rename|"
              r"cancel|delete|remove|drop|edit)")
_EDIT_NTH = (r"(?:the\s+)?(?:first|second|third|fourth|fifth|last|next|top|bottom|that|it|this|"
             r"those|these|them|\d{1,2}(?:st|nd|rd|th))(?:\s+(?:one|event|meeting|reminder|"
             r"appointment|item|thing))?")
_EDIT_REFERENCE_RE = re.compile(
    rf"\b{_EDIT_VERB}\s+{_EDIT_NTH}\b|"
    r"\b(?:the\s+)?(?:first|second|third|fourth|fifth|last|next)\s+(?:one|event|meeting|"
    r"reminder|appointment)\b[^.?!]{0,40}\b(?:to|for|at|until)\b|"
    r"\b(?:make|set)\s+(?:it|that)\s+(?:to\s+|for\s+|at\s+)?(?:\d|noon|midnight|tomorrow|today|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
    r"^\s*actually\b[^.?!]{0,30}\b(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon|tomorrow|today)\b", re.I)
_CALENDAR_ITEM_TOOLS = ("get_upcoming", "get_past_events", "find_free_time", "add_calendar_event",
                        "update_event", "add_reminder", "update_reminder", "search_reminders",
                        "cancel_event")
_CANCEL_VERB_RE = re.compile(r"\b(?:cancel|delete|remove|drop)\b", re.I)


# The edit rule borrows the previous turn's list, so the CURRENT words must still
# point at a calendar item. "delete this file", "remove it from my notes",
# "change that to dark mode", "update that document" and "change it to Spanish"
# are about something else and must not be scoped to calendar tools (or forced to
# update_event, which moves a real Calendar event).
_EDIT_OTHER_DOMAIN_RE = re.compile(
    r"\b(?:files?|folders?|directory|documents?|docs?|e-?mails?|inbox|notes?|messages?|"
    r"paragraphs?|sentences?|lines?|words?|pages?|tabs?|windows?|apps?|settings?|modes?|themes?|"
    r"languages?|subscriptions?|photos?|pictures?|images?|contacts?|passwords?|accounts?|"
    r"trash|bin|desktop|downloads?|volume|brightness|wallpaper|fonts?|spanish|french|german|"
    r"the\s+texts?|that\s+text|this\s+text|my\s+texts?)\b", re.I)
_EDIT_CALENDAR_NOUN_RE = re.compile(
    r"\b(?:events?|meetings?|appointments?|reminders?|calendar|invites?|calls?|schedule|"
    r"stand-?ups?|1:1s?|one-on-ones?|interviews?|lunch|dinner|class)\b", re.I)
_EDIT_TIME_RE = re.compile(
    r"\b(?:\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)|noon|midnight|tonight|tomorrow|today|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|next\s+(?:week|month)|"
    r"(?:an?|\d+)\s+(?:minutes?|mins?|hours?|days?|weeks?)|later|earlier|"
    r"(?:in\s+the\s+)?(?:morning|afternoon|evening)|at\s+\d)\b", re.I)
_EDIT_RENAME_RE = re.compile(r"\b(?:rename|retitle|call\s+it)\b", re.I)
# Another action clause ("... and email the team") belongs to the compound route.
_EDIT_OTHER_ACTION_RE = re.compile(
    r"(?:\b(?:and|then|also)\b|[,;])\s+(?:(?:then|also|please)\s+)*"
    r"(?:e-?mail|text|message|tell|notify|send|remind|add|create|schedule|call|forward|dm|let|ask|"
    r"open|search|look|check|find|show)\b", re.I)
_AGENDA_COUNTS_RE = re.compile(
    r"[^\n:]{1,40}:\s+(?P<events>\d+|no)\s+events?"
    r"(?:,\s+(?P<reminders>\d+|no)\s+reminders?)?[ \t]*(?:\n|$)", re.I)
_EDIT_BARE_CANCEL_RE = re.compile(
    rf"\b{_EDIT_VERB}\s+{_EDIT_NTH}\s*(?:please|for\s+me|now|thanks)?\s*[.!?]*\s*$", re.I)


def _edit_reference_subset(text: str, last_assistant: str | None,
                           last_tools: str | None,
                           last_user: str | None = None) -> RouteDecision | None:
    if (not last_tools or not _EDIT_REFERENCE_RE.search(text)
            or not any(tool in last_tools for tool in _CALENDAR_ITEM_TOOLS)):
        return None
    plain = mask_quoted(text)
    if _EDIT_OTHER_DOMAIN_RE.search(plain) or _EDIT_OTHER_ACTION_RE.search(plain):
        return None
    timed = bool(_EDIT_TIME_RE.search(plain))
    renamed = bool(_EDIT_RENAME_RE.search(plain))
    # Evidence in the user's own words: a calendar noun, a time/new title, or a
    # bare "cancel/delete the second one" whose only content is the reference.
    if not (_EDIT_CALENDAR_NOUN_RE.search(plain) or timed or renamed
            or (_CANCEL_VERB_RE.search(plain) and _EDIT_BARE_CANCEL_RE.search(plain.strip()))):
        return None
    events = reminders = None
    counts = re.search(r"Calendar events?:\s*(\d+);\s*(?:Harbor/Apple\s+)?reminders?:\s*(\d+)",
                       last_assistant or "", re.I)
    # get_upcoming's agenda states its counts in words on its first line
    # ("This week: 9 events, no reminders", "Tomorrow: 1 event, 2 reminders").
    agenda = _AGENDA_COUNTS_RE.match((last_assistant or "").lstrip())
    if counts:
        events, reminders = int(counts.group(1)), int(counts.group(2))
    elif agenda:
        number = lambda value: 0 if not value or value.lower() == "no" else int(value)
        events, reminders = number(agenda.group("events")), number(agenda.group("reminders"))
    elif any(tool in last_tools for tool in ("add_calendar_event", "update_event")):
        events, reminders = 1, 0
    elif any(tool in last_tools for tool in ("add_reminder", "update_reminder", "search_reminders")):
        events, reminders = 0, 1
    else:
        # No counts: use the previous turn's own words, and default to a calendar
        # EVENT, which is what get_upcoming chiefly lists.
        said = f"{last_user or ''} {last_assistant or ''}"
        reminder_words = bool(re.search(r"\b(?:reminders?|to-?dos?|tasks?)\b", said, re.I))
        event_words = bool(re.search(r"\b(?:meetings?|events?|appointments?|calendar)\b", said, re.I))
        events, reminders = (0, 1) if reminder_words and not event_words else (1, 0)
    cancelling = bool(_CANCEL_VERB_RE.search(text))
    only_events = bool(events) and not reminders
    only_reminders = bool(reminders) and not events
    if cancelling:
        subset = ["get_upcoming", "cancel_event"] + ([] if only_events else ["complete_reminder"])
        kind = "cancel"
    elif only_reminders:
        subset, kind = ["get_upcoming", "update_reminder"], "reminder edit"
    elif only_events:
        subset, kind = ["get_upcoming", "update_event"], "calendar event edit"
    else:
        subset, kind = ["get_upcoming", "update_reminder", "update_event"], "calendar/reminder edit"
    # Not forced: which item "the first one" means is sometimes genuinely
    # ambiguous, and the model may ask. The fix is offering the RIGHT tools.
    decision = _mk_scoped(subset, f"{kind} of an item from the previous list -> scoped tools ({len(subset)})",
                          expect=False, light=False, multi=True)
    if kind == "calendar event edit" and (timed or renamed):
        # A calendar event moves only through update_event (a verified native
        # move that keeps its details, always confirmed). Require it, exactly as
        # the "reschedule ..." rule does, instead of letting retrieval flail with
        # update_reminder or a cancel-then-recreate that destroys the details.
        decision.force_first_tool = "update_event"
        decision.expect_tool_first = True
        decision.required_tool_groups = (frozenset({"update_event"}),)
    if not cancelling:
        decision.forbidden_tools = frozenset({"add_calendar_event", "add_reminder", "cancel_event"}
                                             | ({"update_reminder"} if only_events else set()))
    return decision


def _write_continuation_subset(text: str, last_tools: str | None) -> RouteDecision | None:
    """Tools for a request that extends the previous turn's WRITE, inherited the
    same way _confirmation_subset inherits for a bare "yes" — see its docstring
    and _WRITE_CONTINUATION_RE above for the failure this closes.

    Deliberately NOT forced (`expect=False`): the target is often genuinely
    ambiguous ("the day before IT" could mean either of two reminders just
    set), and forcing a tool call there just turns a fair clarifying question
    into three rejected attempts. The fix is making the tool AVAILABLE, not
    making it mandatory — the model can still ask which one, truthfully this
    time, instead of denying it can do this at all.
    """
    if not last_tools or not _WRITE_CONTINUATION_RE.search(text):
        return None
    domains = [d for d in _domains_in(last_tools) if d in _DOMAIN_WRITE_TOOLS]
    if not domains:
        return None
    subset: list[str] = []
    for dom in domains:
        subset += _TOOL_TO_LIGHT_SUBSET.get(
            {"calendar": "get_upcoming", "email": "summarize_emails",
             "messages": "summarize_messages"}.get(dom, ""), [])
        subset += _DOMAIN_WRITE_TOOLS.get(dom, [])
    subset = list(dict.fromkeys(subset))
    return _mk_scoped(
        subset,
        f"continues previous {'+'.join(domains)} write -> inherited tools ({len(subset)})",
        expect=False, light=False)


# The assistant's own "text or email?" question, and the user's bare answer to
# it. Both halves are needed: the answer alone ("email") is indistinguishable
# from a fresh read request ("email" -> inbox lookup), which is exactly what it
# routed to before this existed — a read-only 2-tool subset with no way to send,
# so answering the question Harbor had just asked left it unable to act on the
# answer. Measured on all seven natural phrasings.
_ASKED_CHANNEL_RE = re.compile(
    r"(?=.*\b(?:text|imessage|messages?)\b)(?=.*\b(?:e-?mail)\b).*\?", re.I | re.S)
_CHANNEL_ANSWER_RE = re.compile(
    r"^\s*(?:(?:please\s+|just\s+|lets?\s+|let's\s+|use\s+|do\s+|send\s+(?:it\s+)?"
    r"(?:as\s+|via\s+|by\s+|through\s+)?|via\s+|by\s+|as\s+|through\s+|through\s+"
    r"the\s+)\s*)*(?:a\s+|an\s+|the\s+)?"
    r"(?P<ch>text|texts|texting|imessage|i-message|sms|messages?|msg|"
    r"e-?mail|mail)\b(?:\s+(?:her|him|them|it|message|please))?\s*[.!]?\s*$", re.I)
def _channel_answer_subset(text: str, last_assistant: str | None,
                           last_tools: str | None) -> RouteDecision | None:
    """The user naming a channel in reply to Harbor's own "text or email?".

    Only fires when the PREVIOUS assistant turn actually asked (both channels
    named, with a question mark) — otherwise a bare "email" is just an inbox
    read and must stay one.
    """
    if not last_assistant or not _ASKED_CHANNEL_RE.search(last_assistant):
        return None
    m = _CHANNEL_ANSWER_RE.match(text or "")
    if not m:
        return None
    word = m.group("ch").lower()
    domain = "email" if word.replace("-", "") in ("email", "mail") else "messages"
    reads = (["view_messages", "summarize_messages"] if domain == "messages"
             else ["view_emails", "summarize_emails"])
    # The reads come along so the answer turn can still see what it is
    # summarizing; get_upcoming too, since the pending request is very often
    # "send them my schedule" and its data is a turn behind now.
    subset = reads + ["get_upcoming"] + _DOMAIN_WRITE_TOOLS[domain]
    return _mk_scoped(list(dict.fromkeys(subset)),
                      f"answered the channel question -> {domain} read+write "
                      f"({len(set(subset))})",
                      expect=False, light=False)


def _contextual_reply_subset(text: str, last_tools: str | None) -> RouteDecision | None:
    """A bare reply inherits the channel that supplied the prior message."""
    # "say that works" / "tell them yes" right after reading a thread is the
    # same reply with the verb left implicit.
    # Not a question ("answer honestly, am I overbooked?", "say, what's the
    # weather?") and not a request to pass on data the turn has not read
    # ("tell him what my schedule looks like") — those keep their own routes.
    # An explicit reply verb always continues the thread, whatever its body
    # asks ("reply: can we do 5?"). The implicit forms (say / answer / tell)
    # must not be a question or ask for data the turn has not read:
    # "say, what's the weather?", "tell him what my schedule looks like" and
    # "answer honestly, am I overbooked?" keep their own routes.
    lead = r"^\s*(?:(?:ok(?:ay)?|sure|yes|yeah|just)[,\s]+)?"
    explicit = re.search(lead + r"(?:reply|respond|write\s+back)\b", text, re.I)
    implicit = "?" not in text and re.search(
        lead + r"(?:answer\s+(?:yes|no|them|him|her|that|with)\b|tell\s+(?:them|him|her)|"
        r"say(?!\s*,|\s+(?:it|that|this)\s+again\b|\s+what\b|\s+(?:it|that)\s*[?.!]*$))\b"
        r"(?![^.!?]*\b(?:what|how|when|where|which|who)\b[^.!?]*\bmy\b)", text, re.I)
    if not last_tools or not (explicit or implicit):
        return None
    domains = _domains_in(last_tools)
    if domains == ["messages"]:
        return _mk_scoped(
            ["search_conversations", "view_messages", "summarize_messages",
             "lookup_contact", "send_message", "draft_message"],
            "reply continues previous Messages thread", expect=False, light=False)
    if domains == ["email"]:
        return _mk_scoped(
            ["view_emails", "summarize_emails", "lookup_contact",
             "reply_to_email", "draft_email"],
            "reply continues previous email thread", expect=False, light=False)
    return None


def _confirmation_subset(last_tools: str | None) -> RouteDecision | None:
    """Tools for a bare "yes"/"go ahead", inherited from the previous turn.

    A confirmation names no domain of its own, so the only evidence available is
    what the turn being confirmed actually used. Maps those back to their domain
    (the same table _fragment_continuation uses) and offers that domain's READ
    tools plus its WRITE tools — a confirmation is approving an ACTION, so the
    write half is the point; offering reads alone reproduces the "found it but
    can't act on it" failure that _domain_subset was reworked to eliminate.

    Returns None when the previous turn used no tools, or used only tools with
    no domain mapping (run_shell, create_tool, …) — there is nothing to inherit
    and the full toolset remains the honest answer.
    """
    if not last_tools:
        return None
    subset: list[str] = []
    domains = _domains_in(last_tools)
    if not domains:
        return None
    for dom in domains:
        subset += _TOOL_TO_LIGHT_SUBSET.get(
            {"calendar": "get_upcoming", "email": "summarize_emails",
             "messages": "summarize_messages", "notes": "search_notes"}.get(dom, ""), [])
        subset += _DOMAIN_WRITE_TOOLS.get(dom, [])
    subset = list(dict.fromkeys(subset))
    return _mk_scoped(
        subset,
        f"confirms an action -> previous turn's {'+'.join(domains)} tools "
        f"({len(subset)})",
        # Never FORCE a tool: "yes" can also be confirming something that needs
        # no tool at all, and forcing there turns a fine answer into three
        # rejected attempts (see _mk_scoped's `expect`).
        expect=False, light=False)


def _fragment_continuation(text: str, last_tools: str | None) -> RouteDecision | None:
    """A bare scope fragment ("from yesterday") after a light-read turn ->
    continue the SAME light-read domain on the summarizer, so the follow-up doesn't get
    dumped onto the agent model. `last_tools` is the previous assistant turn's
    tool_digest (comma-joined tool names)."""
    if not last_tools or not _FRAGMENT_RE.match(text.strip()):
        return None
    subset: list[str] = []
    domains: list[str] = []
    for tool, sub in _TOOL_TO_LIGHT_SUBSET.items():
        if tool in last_tools:
            subset += sub
            domains.append(tool.replace("summarize_", "").replace("view_", "")
                           .replace("get_upcoming", "calendar").replace("search_notes", "notes"))
    if not subset:
        return None
    subset = list(dict.fromkeys(subset))
    return _mk_scoped(subset, f"scope follow-up -> continue previous {'+'.join(dict.fromkeys(domains))} read")


# The WRITE tools each domain contributes, added on top of that domain's read
# tools whenever the request also carries a write/compose intent. Kept beside
# the read subsets rather than folded into them so a pure lookup still gets a
# read-only toolset — offering send_email to "what's in my inbox" is both extra
# selection noise and a way to end up sending something nobody asked for.
# Explicit reminder CREATION. Narrower than SCHEDULE_RE on purpose: this is
# only the phrasings where the user is unambiguously asking for a reminder to
# be made, so it is safe to settle the route before the machine-action bailout
# (see _domain_subset) using only the leading verb, ignoring whatever the
# reminder is ABOUT.
from service.reminder_intent import (
    CAPABILITY_INVENTORY_RE as _CAPABILITY_INVENTORY_RE,
    REMINDER_CREATE_RE as _REMINDER_CREATE_RE, has_alert_time,
    asks_alert_time, has_unsupported_alert_clock, is_time_answer,
    is_unsupported_time_answer, resolve_alert_datetime)


# A person named inside the reminder task is not the recipient of an outbound
# message. This shape also needs a schedule lookup before Harbor can ask a useful
# timing question: “before my move-in date” refers to the user's event, while
# “ask Kristy” is simply what the reminder should say.
_EVENT_RELATIVE_REMINDER_RE = re.compile(
    r"\b(?:before|ahead\s+of|prior\s+to)\s+(?:my|the)\s+"
    r"(?:[\w'-]+\s+){0,4}(?:date|day|event|appointment|meeting)\b", re.I)


# A "code" that is a PIN, not a program — door/gate/safe codes, and the
# "the code is 1234" shape. Used to stop CODE_RE claiming these for the coding
# model, which answers them with no tools at all. See its use site.
_PHYSICAL_CODE_RE = re.compile(
    r"\b(?:door|gate|safe|lock|alarm|garage|building|entry|access|gym|locker|"
    r"vault|keypad|pin)\s+code\b|"
    r"\bcode\s+(?:to|for)\s+the\s+(?:door|gate|safe|lock|garage|building|locker)\b|"
    r"\bcode\s+is\s+\d+", re.I)


def _stock_payload_match(text: str) -> re.Match | None:
    return next(iter(_stock_payload_matches(text)), None)


# _LATER_RE's own use site (below) checks _SCHEDULE_ACTION_RE.search(t) too,
# via the `or` folded into its caller — see _domain_subset.


def _reply_routing_text(text: str) -> str:
    match = _REPLY_BODY_RE.match(text)
    if match is None or _AFTER_BODY_ACTION_RE.search(text, match.end("lead")):
        return text
    return match.group("lead")


# An AUTHORED message to a literal address or number ("email jane@x.com asking to
# move our meeting", "text +1 650 555 0134 that I'm outside") already names its
# recipient. Offering lookup_contact anyway let the model search Contacts for the
# person, find nothing, and ask the user to confirm an address they had just
# typed. Bind `to` in code and offer only the send/draft tools, so the model's
# whole job is the subject and body. Conservative: exactly one address or number,
# an outbound verb first, authored content, and nothing before it that names data
# to deliver ("email bob@x.com my calendar" is a delivery, not this).
_COMPOSE_BODY_CUE = re.compile(
    r"\b(?:saying|that\s+says|that|asking|telling|thanking|inviting|reminding|wondering|"
    r"informing|confirming|about|regarding|to\s+(?:ask|tell|say|let|thank|remind|invite|confirm))\b",
    re.I)
_COMPOSE_LEAD_RE = re.compile(
    r"^\s*(?:(?:please|can\s+you|could\s+you|ok|okay)\s+)*"
    r"(?:send|email|e-?mail|text|message|imessage|dm|write|shoot|drop|draft|compose)\b", re.I)
_COMPOSE_HEADER_RE = re.compile(
    r"\s*(?:(?:please|can\s+you|could\s+you|ok|okay)\s+)*"
    r"(?:(?P<direct>e-?mail|text|message|imessage|dm)\s+(?:to\s+)?RECIPIENT|"
    r"(?:send|shoot|drop|write|draft|compose)\s+"
    r"(?:(?:(?:an?|the)\s+)?(?P<before>e-?mail|text|message|imessage|dm)\s+"
    r"(?:to\s+)?RECIPIENT|RECIPIENT\s+(?:(?:an?|the)\s+)?"
    r"(?P<after>e-?mail|text|message|imessage|dm)))\s*", re.I)
# A weekday or "tomorrow" inside the body ("asking to move our meeting to Friday")
# is content, so only real schedule cues mean "send this later".
_SEND_LATER_CUE_RE = re.compile(
    r"\b(?:at|by|around)\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b(?:at|by)\s+(?:noon|midnight)\b|"
    r"\bin\s+(?:an?|\d+)\s+(?:minutes?|hours?|days?)\b|\blater\b|\bschedule[ds]?\b|"
    r"\b(?:tomorrow|tonight)\s+(?:morning|afternoon|evening|night)\b", re.I)


_NO_SEND_RE = re.compile(r"\b(?:(?:do\s+not|don'?t|never)\s+(?:actually\s+)?send|without\s+sending)\b", re.I)
# Another action/domain clause after the body cue, or a request to deliver the
# user's own data, means this is not a plain authored message: leave it to the
# normal route, which claims every clause.
_COMPOSE_OTHER_CLAUSE_RE = re.compile(
    r"(?:\b(?:and|then|also)|,|;)\s+(?:(?:then|also|please|just)\s+)*(?:\w+(?:'\w+)?\s+){0,5}?"
    r"(?:calendar|reminders?|e-?mails?|texts?|messages?|notes?|schedule|agenda)\b", re.I)
_COMPOSE_SOURCE_DATA_RE = re.compile(
    r"\bwhat(?:['’]s|\s+is|\s+are)\s+(?:on|in|next|coming|happening)\b|\bwhat\s+i(?:['’]ve|\s+have)\b|"
    r"\bmy\s+(?:calendar|schedule|agenda|reminders?|unread|inbox|to-?dos?|notes?)\b", re.I)


def _explicit_address_compose(t: str, original: str | None = None) -> RouteDecision | None:
    if (not _COMPOSE_LEAD_RE.match(t) or _SEND_LATER_CUE_RE.search(t)
            or _SCHEDULE_ACTION_RE.search(t) or _REMINDER_CREATE_RE.search(t)):
        return None
    cue = _COMPOSE_BODY_CUE.search(t)
    if not cue or len(re.findall(r"\w+", t[cue.end():])) < 2:
        return None
    # "don't send it" is a cancelled delivery, which the web-request layer owns
    # (it removes every outbound tool). Origin/main never required a send for it
    # and this rule must not add one.
    if _NO_SEND_RE.search(mask_quoted(t)):
        return None
    # Independent clauses and source-data cues in the tail are not this rule's.
    tail = mask_quoted(t[cue.end():])
    if _COMPOSE_OTHER_CLAUSE_RE.search(tail) or _COMPOSE_SOURCE_DATA_RE.search(tail):
        return None
    # Only an operative header can bind a literal recipient. An address in
    # authored prose is never destination/channel evidence or contact proof.
    header = mask_quoted(t[:cue.start()])
    emails = list(_EMAIL_ADDRESS_RE.finditer(header))
    phones = list(_PHONE_NUMBER_RE.finditer(header))
    if len(emails) == 1 and not phones:
        channel, match = "email", emails[0]
    elif len(phones) == 1 and not emails:
        channel, match = "messages", phones[0]
    else:
        return None
    shape = _COMPOSE_HEADER_RE.fullmatch(
        header[:match.start()] + "RECIPIENT" + header[match.end():])
    if not shape:
        return None
    kind = next(value for value in shape.groups() if value).lower().replace("-", "")
    if channel != ("email" if kind == "email" else "messages"):
        return None
    target = match.group().lower() if channel == "email" else match.group().strip()
    draft_only = bool(_DRAFT_ONLY_RE.search(header) or _DRAFT_INTENT_RE.search(mask_quoted(t)))
    if channel == "email":
        tools = ["draft_email"] if draft_only else ["send_email", "draft_email"]
    else:
        tools = ["draft_message"] if draft_only else ["send_message", "draft_message"]
    decision = _mk_scoped(tools, f"explicit {'address' if channel == 'email' else 'number'} compose "
                                 f"-> {tools[0]} (recipient bound)", expect=True, light=False)
    decision.tool_argument_bindings = {name: {"to": target} for name in tools}
    decision.forbidden_tools = frozenset({"lookup_contact"})
    if draft_only:
        # Review intent: never offer, require, or leave room for the send.
        decision.forbidden_tools |= {"send_email", "send_message", "schedule_send"}
    # Withholding lookup_contact is not enough: the model's habit is to "look up
    # the contact first", and with no such tool it stalled three times and gave
    # up without calling anything. Tell it the recipient is settled. The user's
    # ORIGINAL words are kept: the typo-normalised text is for matching only and
    # would rewrite the message body ("Calender" -> "calendar").
    request = original if original is not None else t
    decision.resolved_request = (
        f"{request}\n\n(The recipient is already resolved: {target}. Do not look anyone up "
        f"and do not ask for an address. Write the {'subject and ' if channel == 'email' else ''}"
        f"body from the request, then call {tools[0]}; its recipient is fixed.)")
    return decision


def rule_route(text: str, *, web_request: _WebRequest | None = None) -> RouteDecision | None:
    t = _reply_routing_text(_normalize_typos(text.strip()))
    if _personal_arrival_intent(text):
        return None  # The final arrival boundary owns validation and clarification.
    if (checklist := _checklist_route(t)) is not None:
        return checklist
    if (addressed := _explicit_address_compose(t, text.strip())) is not None:
        return addressed
    if _reminder_is_excluded(t) and _positive_calendar_write_clause(t):
        remainder = _positive_clause_remainder(t)
        timed = bool(_LATER_RE.search(remainder) or _WHEN_RE.search(remainder))
        decision = _mk_scoped(
            ["add_calendar_event"],
            "positive Calendar action after reminder exclusion -> add_calendar_event",
            force="add_calendar_event" if timed else None,
            expect=timed, light=False,
        )
        if timed:
            decision.required_tool_groups = (frozenset({"add_calendar_event"}),)
        return decision
    if (CODE_RE.search(t)
            and re.search(r"\bwhat\s+message\s+is\s+(?:this|the)\s+code\b", t, re.I)):
        return _mk("coding", reason="code explanation, not Messages data")
    # These action nouns are exact tool names in ordinary language. Letting
    # the broad email/notes and document-payload routes claim them first caused
    # `forward_email` to become `search_notes` (because the forward included a
    # note) and a requested .docx write to become another file read.
    if re.search(r"\b(?:forward|fwd)\b[^.?!]{0,100}\b(?:e-?mail|message)\b", t, re.I):
        return _mk_scoped(
            ["view_emails", "forward_email", "lookup_contact"],
            "explicit email forward -> forward_email", force="forward_email",
            light=False)
    if re.search(r"\b(?:write|create|make|save)\b[^.?!]{0,100}"
                 r"\b(?:word\s+(?:document|summary|file)|docx)\b|\.docx\b", t, re.I):
        return _mk_scoped(
            ["write_document"], "explicit Word document -> write_document",
            force="write_document", light=False)
    if re.search(r"\b(?:list|show)\b[^.?!]{0,60}\binstalled\s+skills?\b", t, re.I):
        return _mk_scoped(
            ["harbor_skills"], "installed skill inventory -> harbor_skills",
            force="harbor_skills", light=False)
    if re.search(r"\b(?:convert|change)\s+-?\d+(?:\.\d+)?\s*"
                 r"(?:degrees?\s+)?(?:fahrenheit|celsius|kelvin|°?[fck])\b", t, re.I):
        return _mk_scoped(
            ["convert_units"], "explicit unit conversion -> convert_units",
            force="convert_units", light=False)
    if re.search(r"\b(?:current\s+)?time\s+difference\s+between\b", t, re.I):
        return _mk_scoped(
            ["world_time"], "current time comparison -> world_time",
            force="world_time", light=False)
    if re.search(r"\b(?:calculate|compute)\s+(?:the\s+)?(?:total|sum|cost|price)\b", t, re.I):
        return _mk_scoped(
            ["calculate"], "explicit arithmetic -> calculate",
            force="calculate", light=False)
    if re.search(r"\b(?:calculate|compute)\b[^.?!]{0,80}\bpercent\s+of\b", t, re.I):
        return _mk_scoped(
            ["calculate"], "explicit percentage arithmetic -> calculate",
            force="calculate", light=False)
    if re.search(r"\b(?:list|show|find)\b[^.?!]{0,50}\bcontact\s+names?\b", t, re.I):
        return _mk_scoped(
            ["list_contacts"], "contact-name lookup -> list_contacts",
            force="list_contacts", light=False)
    if re.search(r"\b(?:birthdays?|anniversaries?)\b[^.?!]{0,80}\bcontacts?\b|"
                 r"\bcontacts?\b[^.?!]{0,80}\b(?:birthdays?|anniversaries?)\b", t, re.I):
        return _mk_scoped(
            ["contact_dates"], "contact date lookup -> contact_dates",
            force="contact_dates", light=False)
    if re.search(r"\b(?:mail|messages?|notes?)\b[^.?!]{0,80}\blast\s+sync", t, re.I):
        d = _mk_scoped(
            ["harbor_status"], "source sync status -> harbor_status(sync)",
            force="harbor_status", light=False)
        d.tool_argument_bindings = {"harbor_status": {"topic": "sync"}}
        return d
    if re.search(r"\bwhich\s+model\s+harbor\s+is\s+using\b|"
                 r"\bwhich\s+models?\s+(?:are\s+)?loaded\b", t, re.I):
        return _mk_scoped(
            ["harbor_status"], "Harbor model status -> harbor_status",
            force="harbor_status", light=False)
    if re.search(r"\b(?:list|show)\s+connected\s+mcp\s+servers?\b", t, re.I):
        return _mk_scoped(
            ["harbor_mcp"], "MCP status -> harbor_mcp",
            force="harbor_mcp", light=False)
    if re.search(r"\b(?:free\s+disk|memory\s+pressure|cpu\s+load|uptime)\b", t, re.I):
        return _mk_scoped(
            ["system_status"], "system resource status -> system_status",
            force="system_status", light=False)
    if re.search(r"\b(?:local|public)\s+ip\b|\bwi-?fi\s+network\s+name\b", t, re.I):
        d = _mk_scoped(
            ["system_status"], "network status -> system_status(network)",
            force="system_status", light=False)
        d.tool_argument_bindings = {"system_status": {"section": "network"}}
        return d
    if re.search(r"\bbattery\b[^.?!]{0,80}\b(?:charge|health|cycle\s+count)\b", t, re.I):
        d = _mk_scoped(
            ["system_status"], "battery status -> system_status(battery)",
            force="system_status", light=False)
        d.tool_argument_bindings = {"system_status": {"section": "battery"}}
        return d
    if re.search(r"\b(?:today'?s|daily)\s+(?:briefing|brief)\b", t, re.I):
        return _mk_scoped(
            ["daily_brief"], "daily briefing -> daily_brief",
            force="daily_brief", light=False)
    if (not _REMINDER_CREATE_RE.search(t) and re.search(
            r"\bappend\b[^.?!]{0,120}\b(?:note|notes)\b|"
            r"\b(?:note|notes)\b[^.?!]{0,120}\bappend\b|"
            r"\badd\s+(?:(?:an?|this|that|these|those|some)\s+)?"
            r"(?:lines?|bullets?|sentences?|text|content|(?:agenda\s+)?items?)\b"
            r"[^.?!]{0,80}\bto\b[^.?!]{0,60}\bnotes?\b", t, re.I)):
        d = _mk_scoped(
            ["search_notes", "append_note"], "append to existing note",
            force="append_note", light=False, multi=True)
        d.required_tool_groups = (frozenset({"search_notes"}),
                                  frozenset({"append_note"}))
        return d
    if re.search(r"\b(?:look\s*up|find|show)\b[^.?!]{0,80}"
                 r"\b(?:saved\s+)?(?:phone\s+number|e-?mail\s+address)\b", t, re.I):
        return _mk_scoped(
            ["lookup_contact"], "saved contact detail -> lookup_contact",
            force="lookup_contact", light=False)
    if re.search(r"\b(?:show|list|check)\b[^.?!]{0,80}"
                 r"\b(?:outbound\s+queue|queued\s+(?:emails?|texts?|messages?)|"
                 r"emails?\s+and\s+texts?\s+currently\s+queued)\b", t, re.I):
        return _mk_scoped(
            ["list_scheduled_sends", "cancel_scheduled_send"],
            "scheduled-send queue lookup", force="list_scheduled_sends",
            light=False)
    if re.search(r"\b(?:put|add)\b[^.?!]{0,100}\bexisting\b[^.?!]{0,60}"
                 r"\b(?:note|packing\s+list)\b", t, re.I):
        d = _mk_scoped(
            ["search_notes", "append_note"], "append to existing note",
            force="append_note", light=False, multi=True)
        d.required_tool_groups = (frozenset({"search_notes"}),
                                  frozenset({"append_note"}))
        return d
    if re.search(r"\b(?:build|create|make)\b[^.?!]{0,60}\breusable\s+tool\b", t, re.I):
        return _mk_scoped(
            ["create_tool"], "reusable tool authoring -> create_tool",
            force="create_tool", light=False)
    if re.search(r"\bstopwatch\b", t, re.I):
        return _mk_scoped(
            ["manage_timers"], "stopwatch operation -> manage_timers",
            force="manage_timers", light=False)
    if re.search(r"\b(?:active\s+)?timers?\s+and\s+alarms?\b|"
                 r"\btime\s+remains?\b[^.?!]{0,40}\b(?:timers?|alarms?)\b", t, re.I):
        return _mk_scoped(
            ["manage_timers"], "timer inventory -> manage_timers",
            force="manage_timers", light=False)
    if re.search(r"\bturn\s+wi-?fi\s+(?:on|off)\b", t, re.I):
        d = _mk_scoped(
            ["toggle_setting"], "Wi-Fi power control -> toggle_setting(wifi)",
            force="toggle_setting", light=False)
        d.tool_argument_bindings = {"toggle_setting": {"setting": "wifi"}}
        return d
    if re.search(r"\bvoiceover\b", t, re.I):
        d = _mk_scoped(
            ["toggle_setting"], "accessibility control -> toggle_setting(voiceover)",
            force="toggle_setting", light=False)
        d.tool_argument_bindings = {"toggle_setting": {"setting": "voiceover"}}
        return d
    if re.search(r"\bturn\b[^.?!]{0,40}\b(?:bluetooth|airdrop|"
                 r"do\s+not\s+disturb|low\s+power\s+mode)\b[^.?!]{0,20}\b(?:on|off)\b", t, re.I):
        return _mk_scoped(
            ["toggle_setting"], "system setting control -> toggle_setting",
            force="toggle_setting", light=False)
    if re.search(r"\b(?:screenshot|capture\s+(?:a\s+)?(?:window|screen|area))\b", t, re.I):
        return _mk_scoped(
            ["screen_capture"], "screen capture request -> screen_capture",
            force="screen_capture", light=False)
    if re.search(r"\b(?:remove|clear|delete)\b[^.?!]{0,60}"
                 r"\b(?:overdue|past[- ]due|past)\b[^.?!]{0,50}\breminders?\b", t, re.I):
        return _mk_scoped(
            ["clear_past_reminders"], "past reminder cleanup -> clear_past_reminders",
            force="clear_past_reminders", light=False)
    if re.search(r"\bclear\b[^.?!]{0,60}\breminders?\b[^.?!]{0,60}"
                 r"\bexcept\b", t, re.I):
        d = _mk_scoped(
            ["get_upcoming"], "ambiguous reminder exception -> inspect and clarify",
            force="get_upcoming", light=False)
        d.forbidden_tools = frozenset({"clear_reminders", "clear_past_reminders",
                                       "cancel_event"})
        return d
    if reschedule := (re.match(r"^(?:(?:please|can\s+you|could\s+you|would\s+you|"
                               r"i\s+need\s+you\s+to)\s+)*reschedule\b", t, re.I)
                      or (_calendar_move_request(t) and re.match(
                          r"^(?:(?:please|can\s+you|could\s+you|would\s+you|"
                          r"i\s+need\s+you\s+to)\s+)*(?:move|push|shift|bump|postpone|delay)\b",
                          t, re.I))):
        parts = re.split(r"\b(?:to|for)\b", t[reschedule.end():],
                         maxsplit=1, flags=re.I)
        target_text = parts[0]
        reminder = bool(re.search(r"\breminders?\b", target_text, re.I))
        event = bool(re.search(r"\b(?:events?|meetings?|appointments?)\b", target_text, re.I)
                     or _calendar_move_request(t))
        updating = ["update_reminder"] if reminder else []
        if event and (not reminder or re.search(r"\band\b", target_text, re.I)):
            updating.append("update_event")
        if updating:
            d = _mk_scoped(["get_upcoming", *updating],
                           "reschedule existing item -> " + ", ".join(updating),
                           expect=False, light=False, multi=True)
            # A missing/ambiguous target or change may need a question. An
            # unconditional required group would force an ungrounded update.
            d.forbidden_tools = frozenset({"add_calendar_event", "add_reminder"})
            if "update_event" in updating:
                # update_event resolves the exact occurrence itself and asks
                # when it is ambiguous; never bind a title query as identity
                # here, or cancel and recreate the event.
                d.force_first_tool = "update_event"
                d.expect_tool_first = True
                d.required_tool_groups = (frozenset({"update_event"}),)
                d.forbidden_tools |= frozenset({"cancel_event"})
                if updating == ["update_event"]:
                    d.tool_subset = ["update_event"]
            return d
    if re.search(r"\b(?:add|create|schedule)\b[^.?!]{0,100}"
                 r"\b(?:calendar\s+)?(?:event|meeting)\b", t, re.I):
        return _mk_scoped(
            ["add_calendar_event"], "calendar event creation -> add_calendar_event",
            force="add_calendar_event", light=False)
    if re.search(r"\bbring\b[^.?!]{0,60}\bforward\b[^.?!]{0,60}\bapps?\b|"
                 r"\bbring\s+(?:safari|chrome|finder|mail|messages|notes)\s+forward\b", t, re.I):
        return _mk_scoped(
            ["open_app"], "foreground app switch -> open_app",
            force="open_app", light=False)
    if re.search(r"\b(?:rename|change|move(?![ -]?in\b)|correct)\b[^.?!]{0,100}\breminder\b|"
                 r"\breminder\b[^.?!]{0,100}\b(?:rename|change|move(?![ -]?in\b)|correct)\b", t, re.I):
        return _mk_scoped(
            ["update_reminder"], "reminder update -> update_reminder",
            force="update_reminder", light=False)
    # "How far back can you check my email" — checked BEFORE _domain_subset,
    # which would otherwise claim it as an ordinary email-domain request (as it
    # did live: "email lookup -> scoped tools (2)", handed to a model that then
    # called summarize_emails and dumped a digest instead of answering the
    # range question actually asked). See _SEARCH_COVERAGE_RE's own comment for
    # why this bypasses the model rather than just instructing it harder.
    if _SEARCH_COVERAGE_RE.search(t):
        source = next((key for key, pat in _SEARCH_COVERAGE_DOMAINS if pat.search(t)), "")
        return _mk_direct([("search_coverage", {"source": source} if source else {})],
                          "capability question -> search_coverage (router-direct)")
    if topic := _self_question_topic(t):
        return _mk_direct([("harbor_capabilities", {"query": t, "topic": topic})],
                          f"question about Harbor ({topic}) -> harbor_capabilities (router-direct)",
                          light=False)
    if _CAPABILITY_INVENTORY_RE.search(t):
        return _mk_direct([("harbor_capabilities", {"query": t})],
                          "capability inventory -> harbor_capabilities (router-direct)",
                          light=False)
    if (m := _LOW_POWER_CONDITIONAL_RE.search(t)):
        d = _mk_scoped(["system_status", "toggle_setting"],
                       "conditional battery action -> read then optional setting",
                       force="system_status", light=False, multi=True)
        d.required_tool_groups = (frozenset({"system_status"}),
                                  frozenset({"toggle_setting"}))
        d.conditional_tools = (("system_status", "toggle_setting",
                                "percent_below", int(m.group(1))),)
        d.tool_argument_bindings = {"system_status": {"section": "battery"}}
        return d
    if _BULK_REMINDER_CLEAR_RE.search(t):
        scope = ("today" if re.search(r"\btoday\b", t, re.I)
                 else "tomorrow" if re.search(r"\btomorrow\b", t, re.I)
                 else "all")
        d = _mk_direct([("clear_reminders", {"scope": scope})],
                       f"bulk reminder deletion ({scope}) -> clear_reminders "
                       "(router-direct)", light=False)
        d.required_tool_groups = (frozenset({"clear_reminders"}),)
        d.forbidden_tools = frozenset({"clear_past_reminders", "cancel_event"})
        return d
    if _COMPLETE_RE.search(t) and re.search(r"\breminder\b", t, re.I):
        named = re.search(r"\bcomplete\s+(?:the\s+)?(.{1,48}?)\s+reminder\b", t, re.I)
        title = named.group(1).strip() if named else ""
        if title and title.lower() not in {"this", "that", "it"}:
            d = _mk_direct([("complete_reminder", {"title": title})],
                           "named reminder completion -> complete_reminder (router-direct)",
                           light=False)
        else:
            d = _mk_scoped(["complete_reminder"],
                           "explicit reminder completion -> complete_reminder",
                           force="complete_reminder", light=False)
        d.required_tool_groups = (frozenset({"complete_reminder"}),)
        d.forbidden_tools = frozenset({"cancel_event", "update_event"})
        return d
    # A complete quoted-title lookup must not acquire extra domains from the
    # literal title (e.g. "Lunch Oct 5 and messages").
    from service.workflows.reads import _calendar_read_args
    calendar_args = _calendar_read_args(t, "")
    if calendar_args is not None and calendar_args.get("query"):
        return _mk_direct([("get_upcoming", calendar_args)],
                          "complete titled calendar lookup -> get_upcoming (router-direct)")
    if query := _email_search_query(t):
        return _mk_direct(
            [("view_emails", {"query": query, "count": 10,
                              "strict_match": True})],
            "specific email search -> view_emails (router-direct)")
    if (args := _dated_messages_summary_args(t)) is not None:
        return _mk_direct([("summarize_messages", args)],
                          "dated Messages summary -> summarize_messages (router-direct)")
    if (args := _inline_email_summary_args(t)) is not None:
        return _mk_direct(
            [("summarize_emails", args)],
            "email summary requested in Harbor -> summarize_emails (router-direct)")
    # A bare "summarize my inbox" / "recap my messages" — the whole request, with
    # no qualifier the summarizer would need an argument for (see
    # _DIRECT_SUMMARY_RE's anchoring). Checked before _domain_subset, which would
    # otherwise claim it and hand the model a selection step to reach the same
    # call. Combined with run_agent's existing short-circuit for these
    # pre-synthesized tools, the turn ends with ONE model call total: the
    # summarizer's own internal synthesis.
    if (m := _DIRECT_SUMMARY_RE.match(t)):
        domain = m.group("domain").lower()
        tool = ("summarize_messages"
                if domain.startswith(("message", "text", "imessage"))
                else "summarize_emails")
        return _mk_direct([(tool, {})], f"explicit summary request -> {tool} (router-direct)")
    # Messages/email/calendar/notes requests -> a toolset scoped to the domains
    # actually named, reads and writes both (see _domain_subset).
    #
    # Send intent used to be checked HERE, ahead of the domain builder, and
    # returned the undifferentiated full toolset. That ordering is what broke
    # compound requests from both directions at once: "text Dan" jumped the
    # queue correctly, but "summarize my emails and send them to X" also jumped
    # it and got all 44 tools, which measures WORSE at picking (2/3, and it
    # reached for show_profile) than the 7 tools the request actually needs.
    # _domain_subset now handles send intent itself — it matches the same
    # SEND_*_RE patterns, so "text Dan" still contributes the messages domain,
    # and `writing` adds send_message/lookup_contact on top of the read tools
    # rather than instead of them.
    # Claims for the routes that sit BELOW the _domain_subset call but whose
    # patterns can match a clause anywhere in the sentence. Collected here and
    # handed down so they merge with any data domain instead of being
    # unreachable once one matched — audit rows 1, 2, 5, 6, 8, e.g. "remember
    # that I drive a Subaru, and also check my calendar" silently lost the
    # memory save because the calendar domain returned first.
    #
    # Each mirrors its own route below EXACTLY (same tools, same force, same
    # light), so a request that matches only this one still routes as it
    # always did — _merge_claims reproduces a single claim verbatim.
    if (app := _NAMED_APP_COMMAND_RE.match(t)) is not None:
        verb = app.group("verb").lower()
        tool = "open_app" if verb in {"open", "launch", "start"} else "quit_app"
        return _mk_scoped([tool, "list_running_apps"],
                          f"named app command -> {tool}", light=False)
    if _FILE_LOCATE_RE.match(t):
        return _mk_scoped(["find_files", "list_dir", "read_file"],
                          "file location question -> find_files", light=False)
    _pre: list[_Claim] = []
    if MEMORY_SAVE_RE.search(t):
        _pre.append(_Claim("memory_save", list(_MEMORY_TOOLS),
                           "memory save intent -> remember", force="remember"))
    elif MEMORY_FORGET_RE.search(t):
        _pre.append(_Claim("memory_forget", list(_MEMORY_TOOLS),
                           "memory forget intent -> forget", force="forget"))
    elif MEMORY_QUERY_RE.search(t):
        _pre.append(_Claim("memory_query", list(_MEMORY_TOOLS),
                           "memory query intent -> recall", force="recall"))
    elif SELF_QUERY_RE.search(t):
        _pre.append(_Claim("self_query", ["recall"],
                           "self query -> recall", force="recall"))
    elif _PEOPLE_QUERY_RE.search(t):
        _pre.append(_Claim("people_query", ["recall", *_CONTACT_TOOLS],
                           "people-in-my-life query -> read-only contacts",
                           light=False))
    if _RECENT_RE.search(t) and not _TODO_RE.search(t) and not _PLANNING_RE.search(t):
        _pre.append(_Claim("recency", list(_RECENCY_SOURCES),
                           "recency sweep -> get_recent_activity",
                           force="get_recent_activity"))
    # Device control contributes only when it is NOT the whole request: on its
    # own it keeps its existing unscoped/direct-dispatch route below (which
    # has its own `_direct_device_call` fast path this claim cannot express).
    # A second action can say "remind me" without a data noun. Such a clause
    # still needs the device claim; only the whole single-device ask is direct.
    if ((_DATA_NOUN_RE.search(t) or len(_device_request_clauses(t)) > 1)
            and (hits := _matched_device_tools(t))):
        _pre.append(_Claim("device", hits, "affirmative device clause -> scoped tools",
                           expect=False, light=False, multi=True))
    elif (_SYSTEM_CONTROL_RE.search(t) and not _DATA_NOUN_RE.search(t)
            and (direct := _direct_device_call(t))):
        _pre.append(_Claim("device", [n for n, _ in direct],
                           f"device control -> {direct[0][0]} (router-direct)",
                           light=False, direct_calls=direct))
    if (scoped := _domain_subset(t, _pre)) is not None:
        return scoped
    # Explicit memory intent -> restricted to the three memory tools. Saving a
    # fact is a one-line write with no reasoning in it, so the narrower the
    # advertised toolset the better.
    # Each memory verb forces its OWN tool as the only one on the first step,
    # rather than offering all three and hoping the model picks right (see
    # _mk_scoped's `force`).
    # "create a tool for X" -> actually call create_tool (see CREATE_TOOL_RE).
    # force_first_tool restricts step 1 to that single function, which is the
    # only thing that reliably stops the model talking itself out of it.
    if CREATE_TOOL_RE.search(t):
        d = _mk("agent", tools=True, expect_tool_first=True,
                reason="explicit request to build a tool -> create_tool")
        d.force_first_tool = "create_tool"
        return d

    # Exact-answer computation -> the agent model, but it MUST call a tool first (see
    # COMPUTE_RE). It picks which: run_shell for a one-off, create_tool when
    # the user signals they'll want it again.
    if COMPUTE_RE.search(t):
        return _mk("agent", tools=True, expect_tool_first=True,
                   reason="exact-answer computation -> must run code, not answer from memory")

    # Recency sweep across every app — one cheap no-model read (see
    # tools/recent_tools). force_first_tool guarantees it actually runs rather
    # than the model reaching for a single source and calling that "what's new";
    # the other read tools ride along so it can drill down afterwards.
    if _RECENT_RE.search(t) and not _TODO_RE.search(t) and not _PLANNING_RE.search(t):
        return _mk_scoped(list(_RECENCY_SOURCES),
                          "recency sweep -> get_recent_activity",
                          force="get_recent_activity")

    if MEMORY_SAVE_RE.search(t):
        return _mk_scoped(_MEMORY_TOOLS, "memory save intent -> remember", force="remember")
    if MEMORY_FORGET_RE.search(t):
        return _mk_scoped(_MEMORY_TOOLS, "memory forget intent -> forget", force="forget")
    if MEMORY_QUERY_RE.search(t):
        return _mk_scoped(_MEMORY_TOOLS, "memory query intent -> recall", force="recall")
    if SELF_QUERY_RE.search(t):
        return _mk_scoped(["recall"], "self query -> recall", force="recall")
    if _PEOPLE_QUERY_RE.search(t):
        return _mk_scoped(["recall", *_CONTACT_TOOLS],
                          "people-in-my-life query -> read-only contacts", light=False)
    # Calendar/schedule and email intent that _domain_subset did NOT scope —
    # i.e. it bailed out because the request also reads as a machine action
    # ("open my calendar") or as code authoring. Those need the full toolset,
    # so they get the unscoped agent route on purpose. Ordinary calendar and
    # email requests never reach here: _domain_subset matches SCHEDULE_RE and
    # EMAIL_RE/SEND_EMAIL_RE itself and returns a scoped subset above.
    if SCHEDULE_RE.search(t):
        return _mk("agent", tools=True, reason="calendar/schedule intent -> assistant tools")
    if EMAIL_RE.search(t):
        return _mk("agent", tools=True, reason="email intent -> agent (full toolset)")
    # Machine actions -> agent loop on the tool-capable model. Checked before the
    # code/reason rules so "delete the file", "quit safari", "play my music"
    # reliably get TOOLS instead of leaking to a tool-less completion.
    # A file/document job gets the five tools that job needs, rather than the
    # whole registry (see _DOCUMENT_RE). Checked just before the catch-all so
    # more specific routes above still win — "email me the PDF" is a send, and
    # _domain_subset has already claimed it.
    # NOT when the request also MUTATES: "delete that file", "move that file to
    # Documents" mention a file but need a write tool, which this subset
    # deliberately excludes — a route that fires on the bare noun "file" must
    # not be the one arming a change. Those fall through to the full toolset.
    # (_WRITE_INTENT_RE, not STRONG_ACTION_RE: the latter is about operating
    # APPS and matches none of these, verified.)
    # Tidying/filing/reorganizing files. Checked BEFORE the document-read branch
    # below because that one bails on _WRITE_INTENT_RE, whose verb list contains
    # "move" — so "move my logs into folders" fell through to the undifferentiated
    # 55-tool route, the configuration that measures worst at tool selection, for
    # a job whose whole point is calling one specific tool repeatedly.
    #
    # No `after`: a reorganize is done when every file has been moved, and there
    # is no statically-knowable tool whose result proves that. Letting the
    # narration gate fire early here is how a half-finished move gets reported as
    # complete (multi_round's original never-narrate meaning is correct).
    if _REORGANIZE_RE.search(t) and _DOCUMENT_RE.search(t):
        vague = not _CONCRETE_TARGET_RE.search(t)
        dry_run = bool(re.search(
            r"\b(?:dry[- ]?run|preview|propos(?:ed|al)|before\s+moving)\b|"
            r"\bshow\s+me\b[^.?!]{0,40}\b(?:moves?|changes?|plan)\s+first\b", t, re.I))
        tools = ["find_files", "list_dir", "organize_files"] if dry_run else ["find_files", "list_dir", "move_path", "organize_files"]
        return _mk_scoped(tools,
                          "reorganize files"
                          + (" [dry run]" if dry_run else "")
                          + (" [no target named -> ask first]" if vague else ""),
                          expect=False, multi=True, clarify_target=vague)
    if (_DOCUMENT_RE.search(t) and not _WRITE_INTENT_RE.search(t)
            and not STRONG_ACTION_RE.search(t)):
        # multi=True: this route is inherently two-step for an unnamed file —
        # list_dir finds it, THEN read_file reads it. See RouteDecision.multi_round.
        #
        # after={"read_file"}: once the file's CONTENTS are in context there is
        # nothing left to look up, so narration can drop the think block. A bare
        # listing ("what's in my Downloads") never calls read_file and so never
        # satisfies this — which is the conservative outcome, identical to the
        # behavior before narration_after existed.
        return _mk_scoped(None, "file/document task",
                          expect=False, multi=True, after=frozenset({"read_file"}))
    # Device control / apps & media / live web — three clusters that were the
    # bulk of what still fell through to the full toolset (see their comments).
    # Checked BEFORE _wants_tools, which would otherwise claim them all and
    # return the unscoped route. A request naming a data noun is left alone, so
    # "open my calendar" keeps the whole toolset and the model still gets to
    # choose between open_app and get_upcoming.
    #
    # light=False on all three: these are not read-outs of the user's own
    # calendar/notes/messages, and the warm bulleted voice would be wrong.
    if not _DATA_NOUN_RE.search(t):
        if _SYSTEM_CONTROL_RE.search(t):
            # One unambiguously-named zero-argument tool -> call it here rather
            # than spending a model step deciding what this regex already knows.
            # See _direct_device_call for why anything ambiguous declines.
            if (direct := _direct_device_call(t)):
                return _mk_direct(direct,
                                  f"device control -> {direct[0][0]} (router-direct)",
                                  light=False)
            if len(hits := _matched_device_tools(t)) > 1:
                return _mk_scoped(hits, "compound device control -> resolved tools",
                                  expect=False, light=False, multi=True)
            return _mk_scoped(None, "device control",
                              expect=False, light=False)
        # `not _DOCUMENT_RE` so "open the pdf in my downloads" stays a document
        # task — open/launch is also how people talk about FILES, and open_app
        # cannot do anything with one.
        if _APPS_MEDIA_RE.search(t) and not _DOCUMENT_RE.search(t):
            return _mk_scoped(None, "apps/media",
                              expect=False, light=False)
        if _WEB_RE.search(t) and not (web_request or _classify_web_request(text)).opted_out:
            # Keywords identify a possible domain, not an executable intent.
            # "Explain weather forecasts" may need no tools; a market outlook
            # may need research rather than a quote. Public-search contracts
            # and exact direct calls have already been resolved above.
            return _mk_scoped(_WEB_TOOLS, "possible external information -> model selects tool",
                              expect=False, light=False)
    if _wants_tools(t):
        # Tool intent is certain, the DOMAIN is not — "set a timer for 10
        # minutes" and "throw that in the trash" both land here. Left unscoped
        # on purpose: `route()` fills the subset by retrieval (see the note on
        # RouteDecision about why that is universal rather than opt-in).
        return _mk("agent", tools=True, reason="action verb implies operating the machine")
    # Code authoring/fixing with no machine action -> coding model (now the agent model).
    # If it also names a save location, it needs file access -> agent loop.
    if CODE_RE.search(t):
        if LOCATION_RE.search(t):
            return _mk("agent", tools=True,
                       reason="code request also names a save location -> needs file access")
        # "code" is not always programming. CODE_RE matches the bare word, so
        # "jot down that the door code is 1234" was routed to the coding model
        # with NO tools — the user asked to save a PIN and got a chat reply.
        # Checked here rather than by editing CODE_RE, which several other call
        # sites depend on.
        if not _PHYSICAL_CODE_RE.search(t) and not _SCHOOL_CLASS_RE.search(t):
            return _mk("coding", reason="code-related request")
    # "why is my mac slow/being slow" and "why are YOU slow" both read as an
    # open-ended reasoning question to REASON_RE below — needs_tools=False, no
    # tools offered at all — when both have a deterministic, checkable answer.
    # Checked here, ahead of REASON_RE, for the same reason _JOIN_CALL_RE and
    # _AVAILABILITY_RE are checked ahead of their broader neighbors: a
    # narrow, specific shape should win over a broad catch-all that would
    # otherwise claim it first.
    if re.search(r"\bwhy\s+(?:is|does)\s+(?:my\s+)?(?:mac|computer)\b.{0,20}\bslow\b|"
                r"\bwhy\s+(?:are|is)\s+you\b.{0,20}\bslow\b", t, re.I):
        asks_mac = bool(re.search(r"\b(?:mac|computer)\b", t, re.I))
        asks_harbor = bool(re.search(r"\b(?:you|harbor)\b", t, re.I))
        calls = ([('system_status', {})] if asks_mac else [])
        if asks_harbor:
            calls.append(("harbor_status", {}))
        return _mk_direct(calls, "performance question -> status tools (router-direct)",
                          light=False)
    if HARD_REASON_RE.search(t):
        return _mk("reasoning", reason="hard reasoning -> deliberate effort")
    if REASON_RE.search(t):
        return _mk("general", reason="light reasoning -> fast generalist")
    # Positively trivial ONLY -> fast/the summarizer. Everything else is
    # ambiguous and falls through to route()'s own default handling, which
    # sends it straight to the agent model with a semantically-retrieved tool
    # subset — see route()'s big comment on why there is no LLM classify step
    # any more (it silently mis-classified ~15% of genuinely tool-needing
    # requests).
    if TRIVIAL_RE.match(t) and len(t.split()) <= 8:
        return _mk("fast", reason="trivial chit-chat")
    return None  # ambiguous -> route()'s default handling decides


def _calendar_todo_creation(text: str) -> bool:
    if not _TODO_LIST_CREATE_RE.search(text):
        return False
    remainder = _positive_clause_remainder(text)
    return bool(_TODO_LIST_NOUN_RE.search(remainder)
                and not _TODO_CALENDAR_SOURCE_RE.search(remainder)
                and re.search(r"\b(?:in|inside|on|to)\s+(?:my\s+|the\s+)?"
                              r"(?:cal[ae]ndar|schedule|agenda)\b", remainder, re.I))


def _todo_destination_is_negated(text: str, surface: re.Pattern) -> bool:
    """Keep an explicitly rejected checklist destination out of broad routing."""
    excluded, positive = _domain_clause_state(text, surface)
    remainder = _positive_clause_remainder(text)
    return bool(_TODO_LIST_CREATE_RE.search(text) and excluded and not positive
                and not _TODO_EXTERNAL_SURFACE_RE.search(remainder))


def _positive_notes_todo_calendar_read(text: str) -> bool:
    remainder = _positive_clause_remainder(text)
    calendar_source = _TODO_CALENDAR_SOURCE_RE.search(remainder)
    return bool(_CALENDAR_SURFACE_RE.search(remainder)
                and (calendar_source or (_CALENDAR_READ_RE.search(remainder)
                                        and not _positive_calendar_write_clause(remainder))))


def _positive_calendar_write_clause(text: str) -> bool:
    remainder = _positive_clause_remainder(text)
    return bool(re.search(
        r"\b(?:add|put|create|make|schedule|pencil\s+in)\b[^.?!,;]{0,64}"
        r"\b(?:on|to|in|using)\s+(?:my\s+|the\s+)?"
        r"(?:cal[ae]ndar|schedule|agenda)\b",
        remainder, re.I,
    ))


_PUBLIC_CALENDAR_EVENT_RE = re.compile(
    r"\b(?:public|external)\b[^.?!;]{0,64}\b(?:schedule|agenda|calendar|appointments?|meetings?|events?)\b|"
    r"\b(?:schedule|agenda|calendar|appointments?|meetings?|events?)\s+(?:for|of)\s+(?:the\s+)?[A-Z][\w-]*\b|"
    r"\b(?!(?:Show|Tell|Give|What|Any)\b)[A-Z][\w-]*(?:\s+[A-Z][\w-]*){0,3}\s+"
    r"(?:schedule|agenda|calendar|appointments?|meetings?|events?)\b"
)


def _positive_local_calendar_request(text: str) -> bool:
    remainder = _positive_clause_remainder(text)
    return bool(not _PUBLIC_CALENDAR_EVENT_RE.search(remainder)
                and _CALENDAR_SURFACE_RE.search(remainder)
                and (_CALENDAR_READ_RE.search(remainder)
                     or _CLAUSE_ACTION_RE.search(remainder)))


def _positive_local_reminder_request(text: str) -> bool:
    remainder = _positive_clause_remainder(text)
    return bool(_REMINDER_SURFACE_RE.search(remainder)
                and _CLAUSE_ACTION_RE.search(remainder)
                and not _REMINDER_CREATE_RE.search(remainder))


def _public_calendar_product_query(text: str) -> bool:
    """Recognize news/status questions about Apple's product, never the user's data."""
    product = re.search(r"\b(?:apple\s+calendar|calendar\s+(?:app|application))\b",
                        text, re.I)
    public_state = re.search(
        r"\b(?:current|currently|latest|new|news|happening|updates?|updated|"
        r"changes?|changed|releases?|released|version)\b",
        text, re.I,
    )
    personal_data = re.search(
        r"\b(?:my\s+(?:calendar|schedule|agenda)|appointments?|meetings?|events?)\b",
        text, re.I,
    )
    return bool(product and public_state and not personal_data)


def _local_schedule_absence_query(text: str) -> bool:
    normalized = _normalize_typos(text)
    return bool(
        _ABSENCE_QUESTION_RE.search(normalized)
        and (_CALENDAR_SURFACE_RE.search(normalized)
             or _REMINDER_SURFACE_RE.search(normalized))
    )


def _is_harbor_todo_creation(text: str) -> bool:
    """A list requested in Harbor is chat content, not an implicit app write."""
    if not _TODO_LIST_CREATE_RE.search(text):
        return False
    if _HARBOR_SURFACE_RE.search(text):
        return True
    external = (_TODO_NOTES_DESTINATION_RE.search(text)
                or _TODO_REMINDER_DESTINATION_RE.search(text)
                or re.search(r"\b(?:in|inside|on|to)\s+(?:(?:my|the)\s+)?"
                             r"(?:cal[ae]ndar|schedule|agenda)\b", text, re.I))
    if external and not _calendar_is_excluded(text):
        return False
    if _TODO_CALENDAR_SOURCE_RE.search(text):
        return True
    # No destination means the current Harbor conversation. Do not silently
    # substitute Calendar, Reminders, Notes, or long-term memory.
    return True


def _harbor_todo_decision(request: str, correction: str = "") -> RouteDecision:
    sources, _destination, rejected, rejected_destinations = _checklist_ownership(request)
    if sources:
        decision = _mk_scoped(
            sources,
            "Harbor checklist from explicit sources -> read without an external write",
            force=sources[0], light=True, multi=len(sources) > 1,
        )
        decision.required_tool_groups = tuple(frozenset({name}) for name in sources)
        if "get_upcoming" in sources:
            decision.direct_calls.append(("get_upcoming", {"days": 2}))
        decision.forbidden_tools = frozenset(
            set(decision.forbidden_tools) | set(_ALL_MUTATING_TOOLS)
            | (set(_CALENDAR_ROUTE_TOOLS) - set(sources))
            | (set(_ALL_SOURCES) - set(sources)) | rejected | rejected_destinations
            | {"daily_brief", "recall"})
        decision.resolved_request = (
            request + " Use only the requested source results to make the checklist; "
            "do not create or change any Calendar, Reminder, Notes, or Harbor item."
        )
        return decision
    decision = _mk("fast", reason=(
        "Harbor-visible to-do/checklist -> answer in chat without a write tool"
        + (" (correction preserved)" if correction else "")
    ))
    decision.tool_subset = []
    decision.forbidden_tools = frozenset(
        set(_ALL_MUTATING_TOOLS) | set(_CALENDAR_ROUTE_TOOLS) | set(_ALL_SOURCES)
        | {"daily_brief", "recall"}
    )
    correction_note = (
        f" The user's correction was: {correction!r}."
        if correction else ""
    )
    decision.resolved_request = (
        "Respond directly in Harbor without calling any tool. The user wants a "
        f"Harbor-visible to-do/checklist, based on this request: {request!r}."
        f"{correction_note} Do not claim that anything was saved or added to "
        "Calendar, Reminders, Notes, or memory. If list items are present, "
        "render them as a checklist in the reply. If they are missing, ask "
        "only what items should be included."
    )
    return decision


_NEGATED_CHECKLIST_ACTION_RE = re.compile(
    r"\b(?:do\s+not|don'?t|never)\s+"
    r"(?:add|put|create|make|draft|start|build|write)\b", re.I)


def _checklist_ownership(text: str) -> tuple[list[str], str | None, set[str], set[str]]:
    """Extract ordered source reads, one explicit destination, and rejected sources."""
    sources: list[str] = []
    rejected: set[str] = set()
    for match in _TODO_SOURCE_RE.finditer(_routing_quote_mask(text)):
        source = ("search_reminders" if match.group("domain").lower().startswith("reminder")
                  else "get_upcoming")
        if match.group("negated"):
            rejected.add(source)
            sources = [name for name in sources if name != source]
        elif source not in rejected and source not in sources:
            sources.append(source)

    destination = None
    destination_start = len(text) + 1
    rejected_destinations: set[str] = set()
    masked = _routing_quote_mask(text)
    for match in _TODO_DESTINATION_RE.finditer(masked):
        segment_start = 0
        preceding_connector = ""
        for separator in _CLAUSE_SEPARATOR_RE.finditer(masked[:match.start()]):
            segment_start = separator.end()
            preceding_connector = separator.group("separator").lower()
        prefix = masked[segment_start:match.start()]
        rejected_here = bool(
            match.group("negated")
            or _NEGATED_CHECKLIST_ACTION_RE.search(prefix)
            or preceding_connector.startswith("instead of")
        )
        if rejected_here:
            domain = match.group("domain").lower()
            if domain.startswith("note"):
                rejected_destinations.update({"search_notes", "create_note", "append_note", "delete_note",
                                              "scan_to_note"})
            elif domain.startswith("reminder"):
                rejected_destinations.update(_REMINDER_ROUTE_TOOLS)
            elif domain != "harbor":
                rejected_destinations.update(_CALENDAR_ROUTE_TOOLS)
            continue
        domain = match.group("domain").lower()
        candidate = ("harbor" if domain == "harbor" else
                     "create_note" if domain.startswith("note") else
                     "add_reminder" if domain.startswith("reminder") else
                     "add_calendar_event")
        if match.start() < destination_start:
            destination, destination_start = candidate, match.start()
    return sources, destination, rejected, rejected_destinations


def _checklist_route(text: str) -> RouteDecision | None:
    """Build one ordered checklist plan from grammatical source/destination roles."""
    if not _TODO_LIST_CREATE_RE.search(text):
        return None
    sources, destination, rejected, rejected_destinations = _checklist_ownership(text)
    if not sources and destination is None and rejected_destinations:
        positive = _positive_clause_remainder(text)
        broad_reads = set(_ALL_SOURCES) | {"daily_brief", "recall"}
        if _positive_local_calendar_request(positive):
            decision = _mk_direct(
                [("get_upcoming", {"days": 2})],
                "rejected checklist destination with explicit Calendar replacement read",
            )
            decision.force_first_tool = "get_upcoming"
            decision.forbidden_tools = frozenset(
                (broad_reads | rejected_destinations | rejected) - {"get_upcoming"})
            return decision
        if _positive_local_reminder_request(positive):
            decision = _mk_scoped(
                ["search_reminders"],
                "rejected checklist destination with explicit Reminders replacement read",
                force="search_reminders", light=True,
            )
            decision.required_tool_groups = (frozenset({"search_reminders"}),)
            decision.forbidden_tools = frozenset(
                (broad_reads | rejected_destinations | rejected) - {"search_reminders"})
            return decision
    if not sources and destination is None:
        return _harbor_todo_decision(text)

    destination_tool = None if destination == "harbor" else destination
    if destination_tool is None:
        return _harbor_todo_decision(text)
    tools = [*sources, *([destination_tool] if destination_tool else [])]
    if not tools:
        return _harbor_todo_decision(text)
    decision = _mk_scoped(
        tools,
        "checklist ownership -> source reads before explicit destination",
        force=tools[0], light=destination is None, multi=len(tools) > 1,
    )
    decision.required_tool_groups = tuple(frozenset({name}) for name in tools)
    broad_rejected_reads = ((set(_ALL_SOURCES) | {"daily_brief", "recall"})
                            if rejected_destinations else set())
    decision.forbidden_tools = frozenset(
        set(decision.forbidden_tools) | rejected | rejected_destinations
        | (broad_rejected_reads - set(sources)))
    return decision


def _apply_calendar_exclusion(decision: RouteDecision, text: str) -> None:
    """Remove every calendar execution path after all route contracts merge."""
    if not _calendar_is_excluded(text):
        return
    remainder = _positive_clause_remainder(text)
    restore_reminder_read = _positive_local_reminder_request(remainder)
    restore_reminder_create = (_REMINDER_CREATE_RE.search(remainder)
                               and not _reminder_is_excluded(remainder))
    restore_reminder = restore_reminder_read or restore_reminder_create
    resolved_when = None
    if restore_reminder and has_alert_time(remainder):
        try:
            resolved_when = resolve_alert_datetime(remainder)
        except (TypeError, ValueError, OverflowError):
            resolved_when = None
    can_create_reminder = resolved_when is not None
    forbidden = set(decision.forbidden_tools) | set(_CALENDAR_ROUTE_TOOLS)
    if restore_reminder and (restore_reminder_read or can_create_reminder):
        forbidden -= _REMINDER_ROUTE_TOOLS
    decision.forbidden_tools = frozenset(forbidden)
    if decision.tool_subset is not None:
        decision.tool_subset = [n for n in decision.tool_subset if n not in forbidden]
        if restore_reminder_read and "search_reminders" not in decision.tool_subset:
            decision.tool_subset.append("search_reminders")
        if (restore_reminder_create and can_create_reminder and has_write_intent(remainder)
                and "add_reminder" not in decision.tool_subset):
            decision.tool_subset.append("add_reminder")
    decision.direct_calls = [(n, a) for n, a in decision.direct_calls if n not in forbidden]
    if decision.force_first_tool in forbidden:
        decision.force_first_tool = None
    decision.required_tool_groups = tuple(
        remaining for group in decision.required_tool_groups
        if (remaining := group - forbidden)
    )
    decision.conditional_tools = tuple(
        item for item in decision.conditional_tools
        if not forbidden.intersection(item[:2])
    )
    decision.tool_argument_bindings = {
        name: args for name, args in decision.tool_argument_bindings.items()
        if name not in forbidden
    }
    decision.narration_after -= forbidden
    decision.reason += " · explicit calendar exclusion enforced"
    if restore_reminder_create and can_create_reminder:
        decision.needs_tools = True
        decision.expect_tool_first = True
        decision.force_first_tool = "add_reminder"
        decision.required_tool_groups = (frozenset({"add_reminder"}),)
        decision.tool_argument_bindings["add_reminder"] = {
            "when_iso": resolved_when.isoformat(timespec="minutes")
        }
        decision.reminder_action = "create"
    if not (decision.tool_subset or decision.direct_calls
            or decision.required_tool_groups or decision.conditional_tools):
        decision.needs_tools = decision.reminder_action == "clarify_time"
        decision.expect_tool_first = False
        decision.multi_round = False


def _apply_notes_todo_exclusion(decision: RouteDecision, text: str) -> None:
    """A rejected Notes checklist destination cannot reintroduce broad reads."""
    if not _notes_todo_destination_is_excluded(text):
        return
    allow_calendar_read = _positive_notes_todo_calendar_read(text)
    forbidden = set(decision.forbidden_tools) | {
        "search_notes", "create_note", "append_note", "delete_note", "scan_to_note",
        *_ALL_SOURCES, "daily_brief",
    }
    if allow_calendar_read:
        forbidden.discard("get_upcoming")
    decision.forbidden_tools = frozenset(forbidden)
    if decision.tool_subset is not None:
        decision.tool_subset = [name for name in decision.tool_subset if name not in forbidden]
    decision.direct_calls = [(name, args) for name, args in decision.direct_calls
                             if name not in forbidden]
    decision.required_tool_groups = tuple(
        group for group in decision.required_tool_groups if not group.intersection(forbidden)
    )
    decision.conditional_tools = tuple(
        item for item in decision.conditional_tools if not forbidden.intersection(item[:2])
    )
    decision.tool_argument_bindings = {
        name: args for name, args in decision.tool_argument_bindings.items()
        if name not in forbidden
    }
    decision.narration_after -= forbidden
    if allow_calendar_read:
        if decision.tool_subset is not None and "get_upcoming" not in decision.tool_subset:
            decision.tool_subset.append("get_upcoming")
        decision.direct_calls = [("get_upcoming", {"days": 2})]
        decision.force_first_tool = "get_upcoming"
        decision.expect_tool_first = True
        decision.required_tool_groups = (frozenset({"get_upcoming"}),)
        decision.needs_tools = True
        decision.multi_round = False


def _apply_reminder_exclusion(decision: RouteDecision, text: str) -> None:
    """Withhold only the explicitly rejected reminder alternative."""
    if not _reminder_is_excluded(text):
        return
    remainder = _positive_clause_remainder(text)
    restore_calendar = ((_positive_local_calendar_request(remainder)
                         or _positive_calendar_write_clause(remainder))
                        and not _calendar_is_excluded(remainder))
    forbidden = set(decision.forbidden_tools) | set(_REMINDER_ROUTE_TOOLS)
    if restore_calendar:
        forbidden -= _CALENDAR_ROUTE_TOOLS
    decision.forbidden_tools = frozenset(forbidden)
    if decision.tool_subset is not None:
        decision.tool_subset = [n for n in decision.tool_subset if n not in forbidden]
        if (restore_calendar and _positive_calendar_write_clause(remainder)
                and "add_calendar_event" not in decision.tool_subset):
            decision.tool_subset.append("add_calendar_event")
    decision.direct_calls = [(n, a) for n, a in decision.direct_calls if n not in forbidden]
    # get_upcoming returns Reminders as well as Calendar rows unless asked not to.
    # Withholding the reminder TOOLS does not stop that, so an explicit exclusion
    # must also narrow the read itself.
    decision.direct_calls = [
        (n, {**a, "calendar_only": True}) if n == "get_upcoming" else (n, a)
        for n, a in decision.direct_calls]
    decision.tool_argument_bindings = {
        n: ({**a, "calendar_only": True} if n == "get_upcoming" else a)
        for n, a in decision.tool_argument_bindings.items()}
    if decision.force_first_tool in forbidden:
        decision.force_first_tool = None
    decision.required_tool_groups = tuple(
        remaining for group in decision.required_tool_groups
        if (remaining := group - forbidden)
    )
    decision.conditional_tools = tuple(
        item for item in decision.conditional_tools
        if not forbidden.intersection(item[:2])
    )
    decision.tool_argument_bindings = {
        name: args for name, args in decision.tool_argument_bindings.items()
        if name not in forbidden
    }
    if restore_calendar and _positive_calendar_write_clause(remainder):
        calendar_read_tools = _CALENDAR_ROUTE_TOOLS - {
            "add_calendar_event", "cancel_event", "update_event", "commit_private_meeting",
        }
        if decision.tool_subset is not None:
            decision.tool_subset = [
                name for name in decision.tool_subset
                if name not in calendar_read_tools
            ]
        decision.direct_calls = [
            (name, args) for name, args in decision.direct_calls
            if name not in calendar_read_tools
        ]
        decision.required_tool_groups = tuple(
            remaining for group in decision.required_tool_groups
            if (remaining := group - calendar_read_tools)
        )
        decision.conditional_tools = tuple(
            item for item in decision.conditional_tools
            if not calendar_read_tools.intersection(item[:2])
        )
        decision.tool_argument_bindings = {
            name: args for name, args in decision.tool_argument_bindings.items()
            if name not in calendar_read_tools
        }
        decision.narration_after -= calendar_read_tools
        if decision.force_first_tool in calendar_read_tools:
            decision.force_first_tool = None
    decision.narration_after -= forbidden
    decision.reminder_action = ""
    decision.reason += " · explicit reminder exclusion enforced"
    if restore_calendar and _positive_calendar_write_clause(remainder):
        timed = bool(_LATER_RE.search(remainder) or _WHEN_RE.search(remainder))
        decision.needs_tools = True
        if timed:
            decision.expect_tool_first = True
            decision.force_first_tool = "add_calendar_event"
            decision.required_tool_groups = (frozenset({"add_calendar_event"}),)


def _apply_strict_reminder_write_separation(
        decision: RouteDecision, text: str) -> None:
    """Do not offer incidental Calendar reads for a strict Reminder write."""
    if (decision.reminder_action != "create"
            or decision.force_first_tool != "add_reminder"):
        return
    remainder = _positive_clause_remainder(text)
    if (_positive_local_calendar_request(remainder)
            and _CALENDAR_READ_RE.search(remainder)):
        return
    calendar_read_tools = _CALENDAR_ROUTE_TOOLS - {
        "add_calendar_event", "cancel_event", "update_event", "commit_private_meeting",
    }
    if decision.tool_subset is not None:
        decision.tool_subset = [
            name for name in decision.tool_subset
            if name not in calendar_read_tools
        ]
    decision.direct_calls = [
        (name, args) for name, args in decision.direct_calls
        if name not in calendar_read_tools
    ]
    decision.required_tool_groups = tuple(
        remaining for group in decision.required_tool_groups
        if (remaining := group - calendar_read_tools)
    )
    decision.conditional_tools = tuple(
        item for item in decision.conditional_tools
        if not calendar_read_tools.intersection(item[:2])
    )
    decision.tool_argument_bindings = {
        name: args for name, args in decision.tool_argument_bindings.items()
        if name not in calendar_read_tools
    }
    decision.narration_after -= calendar_read_tools


def _has_independent_explicit_read_clause(
        text: str, surface_re: re.Pattern[str], *, reminder: bool) -> bool:
    clauses = re.split(r"\s*(?:[,;]|\bbut\b|\band\b)\s*",
                       _normalize_typos(text), flags=re.I)
    if len(clauses) < 2:
        return False
    read_action = re.compile(
        r"(?:\b(?:show|check|list|view|read|open)\b|"
        r"^\s*(?:what|when|are\s+there|is\s+there|do\s+i\s+have)\b)",
        re.I,
    )
    for clause in clauses:
        if not (surface_re.search(clause) and read_action.search(clause)):
            continue
        if (_positive_calendar_write_clause(clause)
                or _REMINDER_CREATE_RE.search(clause)):
            continue
        excluded = (_reminder_is_excluded(clause) if reminder
                    else _calendar_is_excluded(clause))
        if not excluded:
            return True
    return False


def _apply_explicit_write_read_compound(
        decision: RouteDecision, text: str) -> None:
    if decision.force_first_tool not in {"add_calendar_event", "add_reminder"}:
        return
    read_tools = []
    if _has_independent_explicit_read_clause(
            text, _CALENDAR_SURFACE_RE, reminder=False):
        read_tools.append("get_upcoming")
    if _has_independent_explicit_read_clause(
            text, _REMINDER_SURFACE_RE, reminder=True):
        read_tools.append("search_reminders")
    read_tools = [
        name for name in read_tools if name not in decision.forbidden_tools
    ]
    if not read_tools:
        return
    for read_tool in read_tools:
        if (decision.tool_subset is not None
                and read_tool not in decision.tool_subset):
            decision.tool_subset.append(read_tool)
        if not any(read_tool in group for group in decision.required_tool_groups):
            decision.required_tool_groups += (frozenset({read_tool}),)
    decision.needs_tools = True
    decision.multi_round = True


def _stock_exact_args(t: str) -> dict | None:
    """Resolve exact short stock spans without asking the model to bucket them."""
    span = re.search(r"\b(?:from|over|for)\s+(?:today\s+and\s+from\s+)?"
                     r"(?:exactly\s+)?(\d+|one|two|three|four|five|six)\s+weeks?\s+ago\b",
                     t, re.I)
    if not span:
        return None
    words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
    raw = span.group(1).lower()
    count = int(raw) if raw.isdigit() else words[raw]
    names = re.search(r"\b(?:share\s+prices?\s+of|prices?\s+of|stocks?\s+(?:of|for))\s+"
                      r"(.+?)(?=\s+(?:(?:and\s+)?compar(?:e|ed|ing)\b|from\b|over\b|for\b))",
                      t, re.I)
    if not names:
        return None
    segment = re.sub(r"\b(?:my|the|shares?|stocks?)\b", " ", names.group(1), flags=re.I)
    symbols = [p.strip(" ,.") for p in re.split(r"\s*(?:,|\band\b)\s*", segment,
                                                flags=re.I) if p.strip(" ,.")]
    if not symbols or any(re.search(r"\b(?:this|that|these|those|them|their|it)\b", symbol, re.I)
                          for symbol in symbols):
        # Unresolved references need model resolution, never a direct quote
        # request for a pronoun masquerading as a company or ticker.
        return None
    return {"symbols": symbols[:4], "period": f"{count} weeks"}


def _apply_execution_contract(decision: RouteDecision, text: str, web_request: _WebRequest) -> None:
    """Attach obligations/negative constraints and make their tools reachable.

    These are structural invariants for high-risk boundary shapes, not prompt
    advice. The agent loop consumes the groups before accepting final prose.
    """
    t = _normalize_typos(text.strip())
    if (web_request.allowed and (
            decision.direct_calls == [("web_search", {"query": web_request.query})]
            or web_request.delivery and decision.tool_argument_bindings.get("web_search") == {"query": web_request.query})):
        # A classified public search topic is not a bag of local commands.
        # Its exact read-only contract was constructed by _direct_web_search.
        return
    groups = list(decision.required_tool_groups)
    forbidden = set(decision.forbidden_tools)
    conditionals = list(decision.conditional_tools)

    def require(*tools: str) -> None:
        group = frozenset(tools)
        if group and group not in groups:
            groups.append(group)

    if (_REMINDER_CREATE_RE.search(t) and not decision.reminder_action
            and not _CAPABILITY_INVENTORY_RE.search(t)):
        decision.reminder_action = "create" if has_alert_time(t) else "clarify_time"
    if decision.reminder_action and has_unsupported_alert_clock(t):
        # A recognizable but unresolved clock is an explicit clarification,
        # including after a time question. Do not retain a retrieved alarm,
        # a forced write, or a guessed date-only binding as an escape hatch.
        decision.reminder_action = "clarify_time"
        decision.tool_subset = ["get_upcoming"]
        decision.direct_calls = []
        decision.force_first_tool = None
        decision.expect_tool_first = False
        decision.required_tool_groups = ()
        decision.tool_argument_bindings = {}
        decision.conditional_tools = ()
        decision.forbidden_tools = frozenset(forbidden | {
            "add_reminder", "add_calendar_event", "set_timer", "remember"})
        decision.needs_tools = True
        decision.light_read = False
        decision.multi_round = True
        return
    if decision.reminder_action:
        forbidden.add("remember")
        decision.tool_subset = list(dict.fromkeys(
            (decision.tool_subset or []) + ["get_upcoming", "add_reminder"]))
        decision.needs_tools = True
        decision.light_read = False
        decision.multi_round = True
        if decision.reminder_action == "create":
            if resolved := resolve_alert_datetime(t):
                decision.tool_argument_bindings.setdefault("add_reminder", {})[
                    "when_iso"] = resolved.isoformat(timespec="minutes")
                # The time is complete and resolved. Force the actual reminder
                # write first so get_upcoming cannot replace it and trigger an
                # unnecessary clarification.
                decision.force_first_tool = "add_reminder"
            if re.search(r"\b(?:before|ahead of|early|earlier|same time|starts|begins)\b", t, re.I):
                require("get_upcoming")
            require("add_reminder")
        else:
            # Missing alert time: allow a lookup/question, never guess the
            # appointment's start time or fabricate a midnight default.
            forbidden.add("add_reminder")
            groups = [g for g in groups if "add_reminder" not in g]
            if _EVENT_RELATIVE_REMINDER_RE.search(t):
                require("get_upcoming")
                decision.force_first_tool = "get_upcoming"
        # An explicitly requested reminder is not another calendar event.
        if not re.search(r"\band\b.*\b(?:add|create|schedule)\b.*\b(?:event|meeting)\b", t, re.I):
            forbidden.add("add_calendar_event")
        # A second "and tell Mom" clause is a second required action. When
        # its channel is explicit, completing only the reminder is incomplete.
        if _AND_NOTIFY_RE.search(t):
            channel = _outbound_channel(t)
            if channel == "messages":
                require("lookup_contact"); require("send_message")
                forbidden |= {"send_email", "draft_message", "draft_email"}
            elif channel == "email":
                require("lookup_contact"); require("send_email")
                forbidden |= {"send_message", "draft_message", "draft_email"}

    # A literal recipient address is already fully resolved. The model was
    # observed calling lookup_contact("samrivera") and stopping on no-match
    # instead of using the address the user supplied. Bind and require the
    # actual send for imperative email requests; drafts/scheduled sends retain
    # their own effect tools and confirmation behavior.
    # The final contract must not reintroduce a body-only address after the
    # compose shortcut correctly declines it. Preserve independent clauses;
    # narrow only a leading authored-message header with a known boundary.
    literal_request = _without_message_body(t)
    if _COMPOSE_LEAD_RE.match(t) and (cue := _COMPOSE_BODY_CUE.search(t)):
        literal_request = t[:cue.start()]
    literal_request = mask_quoted(literal_request)
    if (SEND_EMAIL_RE.search(literal_request) and _outbound_channel(literal_request) == "email"
            and not re.search(r"\b(?:draft|compose|schedule)\b", literal_request, re.I)
            and not _DRAFT_INTENT_RE.search(mask_quoted(t))
            and (address := _EMAIL_ADDRESS_RE.search(literal_request))):
        require("send_email")
        decision.tool_argument_bindings.setdefault("send_email", {})[
            "to"] = address.group(0).rstrip(".,;:!?")
        forbidden.add("lookup_contact")

    # Explicit prohibitions are subtracted after every positive obligation.
    if re.search(r"\bwithout\s+(?:opening|checking|reading)\s+(?:my\s+|the\s+)?inbox\b", t, re.I):
        forbidden |= set(_INBOX_READ_TOOLS)
    if re.search(r"\b(?:do\s+not|don'?t|never)\s+(?:send|email|e-mail|text|message|forward)\b", t, re.I):
        forbidden |= set(_SEND_TOOLS)
    # "don't reply to Sam" forbids a REPLY, scoped to that clause — not the
    # email or forward the rest of the sentence asks for (review of PR #159).
    if re.search(r"\b(?:do\s+not|don'?t|never)\s+(?:reply|respond|write\s+back)\b", t, re.I):
        forbidden.add("reply_to_email")
    positive_remainder = _positive_clause_remainder(t)
    if (re.search(r"\b(?:do\s+not|don'?t|never)\s+(?:add|set|create|change|modify)\b|\bread\s+only\b", t, re.I)
            and not has_write_intent(positive_remainder)):
        forbidden |= set(_ALL_MUTATING_TOOLS)
    if web_request.opted_out or web_request.private:
        forbidden |= {"web_search", "web_fetch", "http_request"}
        if (web_request.opted_out or web_request.explicit or web_request.current
                or re.search(r"\b(?:news|headlines?)\b", t, re.I)):
            forbidden.add("run_shell")
    if re.search(r"\bdo\s+not\b[^.?!]{0,80}\bopen\s+(?:a\s+)?different\s+app\b", t, re.I):
        forbidden |= {"open_app", "switch_app"}
    if re.search(r"\bnot\s+(?:the\s+)?calendar\s+event\b", t, re.I):
        forbidden |= {"cancel_event", "update_event"}

    if re.search(r"\bwi-?fi\s+password\b", t, re.I) and _SELF_SEND_RE.search(t):
        require("search_notes"); require("draft_email")
        forbidden |= {"send_email"}
    if _DOCUMENT_RE.search(t) and re.search(r"\b(?:draft|email)\b", t, re.I):
        require("find_files"); require("read_file"); require("lookup_contact"); require("draft_email")
    if (_DOCUMENT_RE.search(t)
            and re.search(r"\b(?:read|summari[sz]e|inspect|contents?|first\s+(?:few\s+)?lines?)\b",
                          t, re.I)
            and not _REORGANIZE_RE.search(t)):
        require("find_files", "list_dir"); require("read_file")
    if (_WEATHER_PAYLOAD_RE.search(t) and re.search(r"\b(?:rain|outdoor)\b", t, re.I)
            and re.search(r"\bremind", t, re.I)):
        forbidden.discard("add_reminder")
        require("get_upcoming"); require("get_weather"); require("add_reminder")
        conditionals.append(("get_weather", "add_reminder", "rain_chance_above", 0))
    if _PLAIN_TEXT_FILE_RE.search(t) and _NOTES_INTENT_RE.search(t):
        require("search_notes"); require("write_file")
        forbidden |= {"create_note", "append_note", "delete_note", "scan_to_note"}
    if re.search(r"\bremind\s+me\b", t, re.I) and _SELF_SEND_RE.search(t):
        require("add_reminder"); require("draft_email")
        forbidden |= {"send_email"}
    if re.search(r"\bwhat\s+did\s+i\s+tell\s+(?!you\b|harbor\b)\w+\b", t, re.I):
        require("search_conversations", "summarize_messages")
        forbidden |= {"recall", "get_upcoming"}
        decision.clarify_channel = False
    if re.search(r"\bwhat\s+do\s+you\s+know\s+about\s+my\s+calendar\b", t, re.I):
        require("get_upcoming")
        forbidden.add("recall")
    if re.search(r"\bdon'?t\s+forget\s+to\s+email\b", t, re.I):
        require("add_reminder")
        forbidden |= {"remember", "send_email"}
    if _COMPLETE_RE.search(t) and re.search(r"\breminder\b", t, re.I):
        require("complete_reminder")
        forbidden |= {"cancel_event", "update_event"}
    if re.search(r"\bwhy\b.*\b(?:mac|computer)\b.*\bslow\b.*\bharbor\b", t, re.I):
        require("system_status"); require("harbor_status")
    if _CAPABILITY_INVENTORY_RE.search(t):
        require("harbor_capabilities")
        forbidden |= {"send_message", "send_email", "add_reminder"}
    # File reorganization must always expose a non-destructive move primitive.
    # Semantic retrieval is useful for discovery, but it is not a safety
    # boundary: an embedding-score change once dropped both move_path and
    # organize_files while leaving run_shell available.  Keep the alternatives
    # as a structural obligation so the loop can never be forced to improvise
    # a move with rm/mv shell commands.
    if _REORGANIZE_RE.search(t) and _DOCUMENT_RE.search(t):
        if not decision.clarify_target:
            dry_run = bool(re.search(
                r"\b(?:dry[- ]?run|preview|propos(?:ed|al)|before\s+moving)\b|"
                r"\bshow\s+me\b[^.?!]{0,40}\b(?:moves?|changes?|plan)\s+first\b", t, re.I))
            # Bulk organization needs a set operation. One move_path receipt
            # cannot prove that every matching file was moved.
            bulk = bool(re.search(r"\b(?:reorgani[sz]e|organi[sz]e|tidy|sort|group|"
                                  r"rearrange|consolidate|clean\s+up|file\s+away)\b", t, re.I))
            if dry_run:
                forbidden.add("move_path")
                require("find_files", "list_dir")
                require("organize_files")
                decision.tool_subset = ["find_files", "list_dir", "organize_files"]
                decision.tool_argument_bindings["organize_files"] = {"confirm": False}
            elif bulk:
                require("find_files")
                require("organize_files")
                decision.tool_subset = ["find_files", "organize_files"]
                # Discovery is by filename across file types. A generated
                # folder/pdf filter can silently drop part of a mixed set.
                decision.tool_argument_bindings["find_files"] = {"kind": "", "content": False}
            else:
                require("find_files", "list_dir")
                require("move_path", "organize_files")
    if re.search(r"\bmove[ -]?in\s+date\b", t, re.I) and _COMPOSE_RE.search(t):
        require("get_upcoming"); require("search_notes")
        require("search_conversations", "view_messages")
        if SEND_MESSAGE_RE.search(t) or re.search(r"\b(?:send|message)\s+mom\b", t, re.I):
            require("send_message")
        if not any(n == "get_upcoming" for n, _ in decision.direct_calls):
            decision.direct_calls.append(("get_upcoming", {"days": 60}))
    if (stock_sources := _stock_payload_sources(t)) and _COMPOSE_RE.search(t):
        for source in stock_sources:
            require(source)
        if SEND_MESSAGE_RE.search(t) or re.search(r"\b(?:send|message)\s+mom\b", t, re.I):
            require("send_message")
        # The generic unresolved-topic rule must never force calendar here.
        decision.direct_calls = [(n, a) for n, a in decision.direct_calls
                                 if n != "get_upcoming"]
        # Mixed sources need model resolution: a whole-turn symbol/time parse
        # could otherwise apply the Notes payload's symbols to a live lookup.
        if stock_sources == ["get_stock_price"] and (args := _stock_exact_args(t)) is not None:
            decision.direct_calls.append(("get_stock_price", args))
    if (_SCHEDULE_ACTION_RE.search(t) and re.search(r"\b(?:tomorrow|tmrow)\b", t, re.I)):
        require("get_upcoming"); require("schedule_send")
        if not any(n == "get_upcoming" for n, _ in decision.direct_calls):
            decision.direct_calls.append(("get_upcoming", {"days": 2}))

    # Every obligation must be callable. Alternatives are all offered; the
    # contract still requires only one successful member of each group.
    if groups:
        decision.needs_tools = True
        decision.role = "agent"
        decision.model = role_to_model("agent")
        subset = list(decision.tool_subset or [])
        subset += [name for group in groups for name in group]
        subset += [name for name, _ in decision.direct_calls]
        decision.tool_subset = list(dict.fromkeys(subset))
        decision.multi_round = (decision.multi_round or len(groups) > 1
                                or bool(conditionals))

    decision.forbidden_tools = frozenset(forbidden)
    decision.required_tool_groups = tuple(g for g in groups if not g <= forbidden)
    decision.conditional_tools = tuple(dict.fromkeys(conditionals))
    if decision.tool_subset is not None:
        decision.tool_subset = [n for n in decision.tool_subset if n not in forbidden]
    decision.direct_calls = [(n, a) for n, a in decision.direct_calls if n not in forbidden]
    # A forced first tool the same contract forbids can never run; drop the
    # force rather than leave the loop insisting on an unavailable call.
    if decision.force_first_tool in forbidden:
        decision.force_first_tool = None
        decision.expect_tool_first = bool(decision.direct_calls or decision.required_tool_groups)


def _finalize(decision: RouteDecision, text: str, *, web_request: _WebRequest | None = None) -> RouteDecision:
    """Apply model/tool invariants after any classifier source picks a role."""
    # Agentic work must run on the tool-capable agent model (the agent model). The
    # classifier can flag needs_tools on a non-agent role (e.g. fast=the summarizer);
    # the summarizer can't reliably drive the FULL toolset, so force the agent model here.
    # EXCEPTION: a light read route (tool_subset set) deliberately runs the summarizer on
    # a narrow, verified-reliable read-only toolset — don't force it to the agent model,
    # that would defeat keeping the big model asleep.
    # A fully owned Mail contract has already set every execution field. Its
    # quoted topic is opaque data, so generic positive/negative text heuristics
    # cannot reinterpret it here. The public source guard still reads the
    # original request after this housekeeping, with quote-aware policy masking.
    if decision._topical_mail_owner is None:
        _apply_execution_contract(decision, text, web_request or _classify_web_request(text))
        _apply_calendar_exclusion(decision, text)
        _apply_notes_todo_exclusion(decision, text)
        _apply_reminder_exclusion(decision, text)
        _apply_strict_reminder_write_separation(decision, text)
        _apply_explicit_write_read_compound(decision, text)
    # Unavailable compatibility registrations can remain in required groups so
    # the agent loop can return their exact limitation before any model or
    # effect runs.  They must never appear in an offered schema, direct call,
    # forced call, binding, or conditional route.
    from service.tools.registry import is_tool_routable
    if decision.tool_subset is not None:
        decision.tool_subset = [n for n in decision.tool_subset if is_tool_routable(n)]
    decision.direct_calls = [
        (n, args) for n, args in decision.direct_calls if is_tool_routable(n)
    ]
    if decision.force_first_tool and not is_tool_routable(decision.force_first_tool):
        decision.force_first_tool = None
    decision.tool_argument_bindings = {
        n: args for n, args in decision.tool_argument_bindings.items()
        if is_tool_routable(n)
    }
    decision.narration_after = frozenset(
        n for n in decision.narration_after if is_tool_routable(n)
    )
    decision.conditional_tools = tuple(
        item for item in decision.conditional_tools
        if all(is_tool_routable(n) for n in item[:2])
    )
    if decision.needs_tools and not decision.tool_subset and not is_tool_capable(decision.model):
        decision.role = "agent"
        decision.model = role_to_model("agent")
        decision.reason += " · forced agent model (the agent model) for tool use"
    return decision


def _web_route_model() -> str:
    """The model every web-lookup route runs on: the configured agent model.

    Until 2026-10-13 this was a literal Ling id (oQ4e, later oQ6e), pinned
    so that a user-configured agent model (Ornith at the time) was not
    swapped in merely to narrate a search result. The roster has since
    collapsed to one resident model, and the literal drifted out of the
    installed set: oMLX answered `POST /v1/models/Ling-3.0-tiny-oQ6e/load`
    with 404, unloaded and reloaded the resident model for a "runtime
    settings variant", and the next two /agent turns failed with 409. A
    model id written into the router can only ever go stale, so the role is
    resolved at route time instead; tests/test_router_roster_models.py keeps
    router.py free of model literals.
    """
    return role_to_model("agent")


def _pin_web_decision(decision: RouteDecision) -> RouteDecision:
    """Apply after finalization so execution-contract widening cannot undo it.

    Keeps the web boundary (no shell, no raw HTTP) and the agent model even
    when a generic fallback or a later merge would have picked another role's
    model for the narration.
    """
    decision.model = _web_route_model()
    decision.forbidden_tools = frozenset(
        set(decision.forbidden_tools) | {"run_shell", "http_request"})
    if decision.tool_subset is not None:
        decision.tool_subset = [
            name for name in decision.tool_subset
            if name not in decision.forbidden_tools
        ]
    return decision


def _bind_public_web_source(decision: RouteDecision, request: _WebRequest) -> None:
    """Bind a public source independently of any recipient or delivery text."""
    if not request.allowed:
        raise ValueError("Cannot bind a prohibited or unresolved public search")
    decision.tool_argument_bindings["web_search"] = {"query": request.query}
    decision.required_tool_groups = tuple(dict.fromkeys(
        (*decision.required_tool_groups, frozenset({"web_search"}))))
    _pin_web_decision(decision)


def _direct_web_search(query: str, reason: str) -> RouteDecision:
    """Run dedicated search first and narrate it on the configured agent model."""
    decision = _mk_direct([("web_search", {"query": query})], reason, light=False)
    decision.tool_argument_bindings = {"web_search": {"query": query}}
    decision.required_tool_groups = (frozenset({"web_search"}),)
    # The one-tool subset already withholds these; keep the prohibition
    # explicit as defense in depth against an invented API-key fallback.
    decision.forbidden_tools = frozenset({"run_shell", "http_request"})
    decision.resolved_request = (
        f"Find and summarize {query}. Report only supported findings from the "
        "search results; say when coverage is insufficient."
    )
    return decision


def _public_delivery_decision(request: _WebRequest) -> RouteDecision:
    """Consume the frozen source/delivery contract without reparsing user text."""
    delivery = request.delivery
    if not request.allowed or delivery is None or delivery.target_missing or request.delivery_cancelled:
        raise ValueError("A permitted source and parsed delivery are required")
    tools = ["web_search"]
    groups = [frozenset({"web_search"})]
    if delivery.channel is None:
        tools.append("lookup_contact")
        groups.append(frozenset({"lookup_contact"}))
        effect = None
    else:
        effect = ("schedule_send" if delivery.scheduled else
                  ("draft_message" if delivery.channel == "messages" else "draft_email") if delivery.draft_only else
                  ("send_message" if delivery.channel == "messages" else "send_email"))
        literal = delivery.phone if delivery.channel == "messages" else delivery.address
        if not delivery.self_delivery and not literal:
            tools.append("lookup_contact")
            groups.append(frozenset({"lookup_contact"}))
        tools.append(effect)
        groups.append(frozenset({effect}))
    decision = _mk_scoped(tools, "typed public source -> recipient -> delivery", light=False,
                          expect=effect is not None, multi=True, clarify_channel=effect is None)
    decision.required_tool_groups = tuple(groups)
    decision.forbidden_tools = frozenset((_CHANNEL_OUTBOUND_TOOLS | {"forward_email"}) - {effect})
    if "lookup_contact" in tools and delivery.recipient:
        decision.tool_argument_bindings["lookup_contact"] = {"name": delivery.recipient}
    if effect:
        literal = delivery.phone if delivery.channel == "messages" else delivery.address
        if literal:
            decision.tool_argument_bindings[effect] = {"to": literal}
            decision.forbidden_tools |= {"lookup_contact"}
    _bind_public_web_source(decision, request)
    return decision


_DEPENDENT_PUBLIC_RESULT_RE = re.compile(
    r"\b(?:it|this|that|them|"
    r"the\s+(?:(?:latest|current|recent|breaking)\s+)?"
    r"(?:news|result|results|findings|summary|update|updates)|"
    r"an?\s+(?:result|summary|update)|"
    r"what\s+you\s+(?:find|found))\b",
    re.I,
)


def _command_clauses(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in re.split(r"\s*;\s*", text) if part.strip())


def _has_public_source_clause(text: str, request: _WebRequest) -> bool:
    if (request.query
            or (request.provenance.value == "external"
                and not request.independent_task)
            or ((request.explicit or request.current)
                and request.provenance.value == "external")):
        return True
    for clause in _command_clauses(text):
        candidate = _classify_web_request(
            clause, None, recent_users=(), last_assistant=None)
        if (candidate.query
                or (candidate.provenance.value == "external"
                    and not candidate.independent_task)
                or ((candidate.explicit or candidate.current)
                    and candidate.provenance.value == "external")):
            return True
    return False


def _is_no_web_public_write(text: str, request: _WebRequest) -> bool:
    has_effect = bool(
        request.write_intent
        or _checklist_route(text) is not None
        or any(
            _authored_delivery_action(clause) is not None
            or _authored_calendar_action(clause) is not None
            for clause in _command_clauses(text)
        )
    )
    return bool(
        request.opted_out
        and has_effect
        and re.search(r"\b(?:brows(?:e|ing)|web|internet|online|offline)\b",
                      text, re.I)
        and _has_public_source_clause(text, request)
    )


def _restrict_no_web_action(decision: RouteDecision, allowed: set[str]) -> RouteDecision:
    from service.tools.registry import REGISTRY
    decision.forbidden_tools |= frozenset(set(REGISTRY) - allowed)
    return _pin_web_decision(decision)


_DELIVERY_CONTENT_CUE = (
    r"(?:\s*:\s*|\s+(?:saying|that|containing|"
    r"with\s+(?:(?:the|a)\s+)?(?:message|body|content)"
    r"(?:\s+(?:saying|that))?)\s+)"
)


def _authored_delivery_action(text: str) -> tuple[str, bool, str, str] | None:
    """Return channel, draft intent, recipient, and literal authored payload."""
    root = text.strip().rstrip(".!?")
    patterns = (
        re.compile(
            r"^(?P<mode>send|draft|compose|write)\s+(?:an?\s+)?"
            r"(?P<channel>email|message|text)\s+to\s+(?P<recipient>.+?)"
            + _DELIVERY_CONTENT_CUE + r"(?P<payload>.+)$", re.I),
        re.compile(
            r"^(?P<mode>send|draft|compose|write)\s+(?P<recipient>.+?)\s+"
            r"(?:an?\s+)?(?P<channel>email|message|text)"
            + _DELIVERY_CONTENT_CUE + r"(?P<payload>.+)$", re.I),
        re.compile(
            r"^(?P<channel>email|message|text)\s+(?P<recipient>.+?)"
            + _DELIVERY_CONTENT_CUE + r"(?P<payload>.+)$", re.I),
        re.compile(
            r"^(?P<channel>message|text)\s+"
            r"(?P<recipient>(?:my\s+)?[^\s:]+)\s+(?P<payload>.+)$",
            re.I,
        ),
        re.compile(
            r"^(?P<channel>email)\s+"
            r"(?P<recipient>[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,})\s+"
            r"(?P<payload>.+)$", re.I),
    )
    for pattern in patterns:
        match = pattern.match(root)
        if not match:
            continue
        values = match.groupdict()
        recipient = values["recipient"].strip(" \t'\"")
        payload = values["payload"].strip(" \t'\"")
        if not recipient or not payload:
            continue
        channel = "email" if values["channel"].lower() == "email" else "messages"
        draft = (values.get("mode") or "").lower() in {
            "draft", "compose", "write"
        }
        return channel, draft, recipient, payload
    return None


def _standalone_authored_draft_decision(text: str) -> RouteDecision | None:
    authored = _authored_delivery_action(text)
    if authored is None:
        return None
    channel, draft_only, recipient, payload = authored
    if not draft_only:
        return None
    effect = "draft_message" if channel == "messages" else "draft_email"
    email_literal = bool(re.fullmatch(
        r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", recipient, re.I))
    phone_literal = bool(re.fullmatch(r"\+?[\d() .-]{7,}", recipient))
    self_delivery = recipient.casefold() in {"me", "myself"}
    tools = []
    if not (email_literal or phone_literal or self_delivery):
        tools.append("lookup_contact")
    tools.append(effect)
    decision = _mk_scoped(
        tools,
        "authored write/draft/compose request -> draft-only delivery",
        light=False,
        multi=len(tools) > 1,
    )
    decision.force_first_tool = tools[0]
    decision.required_tool_groups = tuple(frozenset({name}) for name in tools)
    decision.resolved_request = text
    decision.forbidden_tools |= frozenset({"send_message", "send_email", "schedule_send"})
    if "lookup_contact" in tools:
        decision.tool_argument_bindings["lookup_contact"] = {"name": recipient}
    effect_args = {"to": recipient}
    if channel == "messages":
        effect_args["text"] = payload
    else:
        effect_args["subject"] = payload[:80]
        effect_args["body"] = payload
    decision.tool_argument_bindings[effect] = effect_args
    return decision


_BARE_SEND_RE = re.compile(
    r"^\s*(?:(?:ok(?:ay)?|yes|yeah|yep|sure|alright|go\s+ahead(?:\s+and)?|please|just)[,\s]+)*"
    r"(?:send|fire)(?:\s+(?:it|that|this|them))?(?:\s+(?:off|out|now|over|please))*\s*[.!]*\s*$",
    re.I)

# A request to WRITE a piece of creative text for the user to read: "compose a
# haiku about the ocean", "write a two-line birthday message for my coworker".
# The answer is the text itself. Without this, the incidental nouns decided the
# route ("message" -> Messages lookup, "compose" -> channel-ambiguous send with
# a forced search_notes topic lookup) and the loop insisted on a tool step the
# request never had. Delivery ("to Sam", "text it", "and send it"), a Notes
# destination, or the user's own data as source material keep the normal
# routes: then a tool really is part of the job.
_CREATIVE_FORM = (
    r"(?:poems?|haikus?|limericks?|sonnets?|toasts?|stor(?:y|ies)|jokes?|songs?|lyrics|raps?|"
    r"riddles?|captions?|taglines?|slogans?|speech(?:es)?|verses?|couplets?|acrostics?|"
    r"(?:thank[- ]you|sympathy|condolence|love)\s+notes?|"
    r"(?:birthday|anniversary|congratulations|congrats|graduation|wedding|retirement|"
    r"get[- ]well|holiday|farewell|welcome)\s+(?:messages?|wish(?:es)?|cards?|greetings?|notes?)|"
    r"(?:messages?|wish(?:es)?|cards?|greetings?)\s+for\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:birthday|anniversary|graduation|wedding|retirement))"
)
_CREATIVE_WRITING_RE = re.compile(
    r"^\s*(?:(?:please|pls|can\s+you|could\s+you|would\s+you|will\s+you|hey)[,\s]+)*"
    r"(?:write|compose|pen|craft|give|come\s+up\s+with|make\s+up|think\s+up)\s+"
    r"(?:me\s+|us\s+)?(?:(?:a|an|some|one|two|three|four|five|\d+)\s+)?"
    r"(?:[\w'-]+\s+){0,4}?" + _CREATIVE_FORM + r"\b"
    r"(?P<tail>[^.!?]*)[.!?\s]*$", re.I)
_CREATIVE_DELIVERY_RE = re.compile(
    r"\b(?:send|text|e-?mail|imessage|dm|deliver|post|share|save|forward|draft|message|slack|"
    r"whatsapp|tweet|schedule|queue|pin|print|copy)\b|"
    r"\b(?:calendar|reminders?|screenshots?|screen|photos?|pictures?|images?|clipboard|files?)\b|"
    r"\bto\s+(?!celebrate\b|mark\b|honou?r\b|say\b|thank\b|cheer\b|welcome\b|wish\b)"
    r"(?:my\s+|the\s+)?[\w'-]+\b|"
    r"\b(?:my|our)\s+(?:notes?|e-?mails?|inbox|messages?|texts?|calendar|schedule|"
    r"reminders?|files?|documents?|downloads|desktop)\b|"
    r"\b(?:based\s+on|using|from)\s+(?:my|our|the)\b", re.I)


def _creative_writing_decision(text: str) -> RouteDecision | None:
    match = _CREATIVE_WRITING_RE.match(mask_quoted(text))
    if match is None or _CREATIVE_DELIVERY_RE.search(match.group("tail")):
        return None
    # Any further clause ("..., then message Dana with it", "... and put it on
    # her calendar") is another request; the normal routes keep its tools.
    if re.search(r"[;,]\s*\w|\bthen\b|\band\s+(?:then\s+|also\s+)?(?:please\s+)?"
                 r"(?!(?:a|an|the|my|his|her|their|our|its)\b)[a-z]+(?:\s+(?:it|them|that|this)\b)",
                 match.group("tail"), re.I):
        return None
    decision = _mk("general", reason="creative writing request -> answer without tools")
    decision.forbidden_tools = frozenset({"web_search", "web_fetch", "http_request", "run_shell"})
    return decision


def _authored_calendar_action(text: str) -> tuple[str, str] | None:
    """Return the full command and authored title for a local Calendar write."""
    root = text.strip().rstrip(".!?")
    placement = re.match(
        r"^(?:put|place|add|schedule)\s+(?P<title>.+?)\s+"
        r"(?:on|to|in)\s+(?:my\s+)?calendar\b(?P<when>.*)$",
        root,
        re.I,
    )
    event = re.match(
        r"^(?:create|add|schedule)\s+(?:an?\s+)?(?:calendar\s+)?event\s+"
        r"(?:called|named|for)\s+(?P<title>.+?)(?=\s+(?:today|tomorrow|"
        r"tonight|next\b|on\b|at\s+\d)|$)",
        root,
        re.I,
    )
    match = placement or event
    if not match:
        return None
    title = match.group("title").strip(" \t'\"")
    return (text.strip(), title) if title else None


def _no_web_public_write_decision(
        text: str, request: _WebRequest) -> RouteDecision | None:
    """Resolve opted-out public-result effects before any executable route.

    A prohibited lookup has no result to save, summarize, send, or convert
    into another local object.  Only action content independently authored in
    the same request survives, and it receives the smallest executable scope.
    """
    if not _is_no_web_public_write(text, request):
        return None

    if _REMINDER_CREATE_RE.search(mask_quoted(text)):
        # A no-browse prefix does not make an incomplete or alternative
        # reminder continuation safe. Preserve the independently authored
        # single-reminder path only after consuming that whole continuation.
        positive = [clause for clause in request.continuations if not clause.negated]
        if (len(positive) != 1
                or (local := _complete_reminder_clause(positive[0].text)) is None
                or local.tool_subset != ["add_reminder"]):
            return None

    checklist = _checklist_route(text)
    if checklist is not None and {"get_upcoming", "search_reminders"}.intersection(
            checklist.tool_subset or ()):
        return _restrict_no_web_action(checklist, set(checklist.tool_subset or ()))

    authored_note = None
    authored_reminder = None
    authored_calendar = None
    for clause in request.continuations:
        if clause.negated:
            continue
        if clause.action == "create_note":
            match = re.match(
                r"^\s*(?:please\s+)?(?:save|log|store|record)\s+(.+?)\s+"
                r"(?:to|in|into)\s+(?:(?:my|apple)\s+)?notes?\s*[.!?]*$",
                clause.text,
                re.I | re.S,
            )
            if match:
                content = match.group(1).strip(" \t\r\n'\"")
                if content and not _DEPENDENT_PUBLIC_RESULT_RE.search(content):
                    authored_note = content
                    break
        elif clause.action == "add_reminder":
            if not _DEPENDENT_PUBLIC_RESULT_RE.search(clause.text):
                authored_reminder = clause
                break
        elif not _DEPENDENT_PUBLIC_RESULT_RE.search(clause.text):
            local_request = request.continuation_request(clause)
            local_route = rule_route(clause.text, web_request=local_request)
            if (local_route is not None
                    and "add_calendar_event" in (local_route.tool_subset or ())):
                authored_calendar = (
                    _authored_calendar_action(clause.text)
                    or (clause.text, None)
                )
                break

    if authored_calendar is None:
        for action_text in reversed(_command_clauses(text)):
            parsed_calendar = _authored_calendar_action(action_text)
            if (parsed_calendar is not None
                    and not _DEPENDENT_PUBLIC_RESULT_RE.search(action_text)):
                authored_calendar = parsed_calendar
                break

    if authored_note is not None:
        decision = _mk_scoped(
            ["create_note"],
            "no-web public request retains independently authored local note",
            light=False,
        )
        decision.force_first_tool = "create_note"
        decision.required_tool_groups = (frozenset({"create_note"}),)
        return _restrict_no_web_action(decision, {"create_note"})

    if authored_reminder is not None:
        local_request = request.continuation_request(authored_reminder)
        decision = rule_route(authored_reminder.text, web_request=local_request)
        if decision is not None and "add_reminder" in (decision.tool_subset or ()):
            decision = _finalize(
                decision, authored_reminder.text, web_request=local_request)
            return _restrict_no_web_action(decision, set(decision.tool_subset or ()))

    if authored_calendar is not None:
        calendar_text, calendar_title = authored_calendar
        decision = _mk_scoped(
            ["add_calendar_event"],
            "no-web public request retains independently authored calendar event",
            light=False,
        )
        decision.force_first_tool = "add_calendar_event"
        decision.required_tool_groups = (frozenset({"add_calendar_event"}),)
        decision.resolved_request = calendar_text
        if calendar_title:
            decision.tool_argument_bindings["add_calendar_event"] = {
                "title": calendar_title
            }
        return _restrict_no_web_action(decision, {"add_calendar_event"})

    delivery_texts = list(reversed(_command_clauses(text)))
    if request.delivery:
        delivery_texts.insert(0, request.delivery.text)
    seen_delivery_texts = set()
    for delivery_text in delivery_texts:
        if delivery_text in seen_delivery_texts:
            continue
        seen_delivery_texts.add(delivery_text)
        authored_delivery = _authored_delivery_action(delivery_text)
        if authored_delivery is not None:
            channel, draft_only, recipient, payload = authored_delivery
            if _DEPENDENT_PUBLIC_RESULT_RE.search(payload):
                continue
            effect = (("draft_message" if draft_only else "send_message")
                      if channel == "messages"
                      else ("draft_email" if draft_only else "send_email"))
            tools = []
            email_literal = bool(re.fullmatch(
                r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", recipient, re.I))
            phone_literal = bool(re.fullmatch(r"\+?[\d() .-]{7,}", recipient))
            literal = email_literal or phone_literal
            self_delivery = recipient.casefold() in {"me", "myself"}
            if not literal and not self_delivery:
                tools.append("lookup_contact")
            tools.append(effect)
            decision = _mk_scoped(
                tools,
                "no-web public request retains independently authored delivery",
                light=False,
                multi=len(tools) > 1,
            )
            decision.force_first_tool = tools[0]
            decision.required_tool_groups = tuple(
                frozenset({name}) for name in tools)
            decision.resolved_request = delivery_text
            if "lookup_contact" in tools:
                decision.tool_argument_bindings["lookup_contact"] = {
                    "name": recipient
                }
            effect_args = {"to": recipient}
            if channel == "messages":
                effect_args["text"] = payload
            else:
                effect_args["subject"] = payload[:80]
                effect_args["body"] = payload
            decision.tool_argument_bindings[effect] = effect_args
            return _restrict_no_web_action(decision, set(tools))

    from service.tools.registry import REGISTRY
    decision = _mk(
        "agent",
        reason="no-web public result is unavailable for dependent continuation",
    )
    decision.resolved_request = (
        "Browsing is disabled, so no public result exists to summarize or send. "
        "Please provide the content for a local action."
    )
    decision.needs_tools = False
    decision.expect_tool_first = False
    decision.tool_subset = []
    decision.forbidden_tools = frozenset(REGISTRY)
    return _pin_web_decision(decision)


async def _deliberate_decision(text: str, request: "_WebRequest", why: str) -> RouteDecision:
    """A prohibition ("do not lock my screen") or a sentence about words ('explain
    the phrase "lock my screen"') must reach the model, which reads the whole
    sentence. No direct call, forced tool or typed task may act on its keywords.
    The menu is retrieved from the sentence with quoted words masked, and the tool
    choice stays automatic."""
    core = [name for name in await _semantic_core(mask_quoted(text))
            if name not in {"plan_meeting", "commit_private_meeting"}]
    # Interpretation-only requests have no private meeting contract. An
    # incidental lexical match must not activate its local transport boundary.
    decision = _mk("agent", tools=True, expect_tool_first=False, source="default",
                   reason=f"{why} -> retrieved tools ({len(core)}), model decides")
    decision.tool_subset = core
    decision.multi_round = True
    private = replace(
        request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
        public_reference=False, inherited=False, clarification=None)
    # Finalize on the masked sentence: the execution contract re-derives forced
    # tools from the text, and quoted words must not re-arm what was just disarmed.
    return _interpretation_only(_finalize(decision, mask_quoted(text), web_request=private))


def _interpretation_only(decision: RouteDecision) -> RouteDecision:
    """Keep the menu/exclusions but never re-arm a declined deterministic call.

    An unmet required group implicitly forces a tool in the agent loop too.
    """
    decision.direct_calls = []
    decision.force_first_tool = None
    decision.expect_tool_first = False
    decision.required_tool_groups = ()
    decision.tool_argument_bindings = {}
    decision.conditional_tools = ()
    decision.reminder_action = ""
    decision.narration_after = frozenset()
    decision.multi_round = True
    return decision


def _compound_device_write(clause: str) -> RouteDecision | None:
    """Bounded affirmative writes, interpreted by the ordinary approved loop.

    These are scoped clause menus, never direct calls or inferred arguments.
    Full consumption prevents quoted titles, conditions and unexplained tails
    from arming a device tool beside a reminder.
    """
    prefix = r"(?:please\s+|(?:can|could|would)\s+you\s+)?"
    suffix = r"(?:\s+(?:please|now))?[.!?\s]*"
    patterns = (
        ("toggle_setting", r"(?:(?:turn|switch)\s+(?:(?:on|off)\s+(?:(?:my|the)\s+)?wi-?fi|"
         r"(?:(?:my|the)\s+)?wi-?fi\s+(?:on|off))|"
         r"(?:enable|disable)\s+(?:(?:my|the)\s+)?wi-?fi)"),
    )
    for name, body in patterns:
        if re.fullmatch(prefix + body + suffix, clause.strip(), re.I):
            d = _mk_scoped([name], "complete device write clause -> model interprets",
                           force=name, light=False, multi=True)
            if name == "toggle_setting":
                d.tool_argument_bindings = {"toggle_setting": {"setting": "wifi"}}
            return d
    return None


def _complete_companion_read(clause: str) -> RouteDecision | None:
    """Reuse read intents only after their entire source/filter grammar fits.

    The broader rule router deliberately recognizes substrings. That metadata
    is reusable here, but only a consumed whole clause can authorize a sibling
    reminder effect. Unexplained residual prose is not a search/name modifier.
    """
    text = clause.strip(" .!?")
    # 'Check my inbox' is the same unqualified read scope, with its ordinary
    # route metadata preserved below (not a new router-direct summary call).
    summary = re.sub(r"^((?:(?:can|could)\s+you\s+|please\s+)?)(?:check|read)\s+",
                     r"\1summarize ", text, flags=re.I)
    complete = bool(_DIRECT_SUMMARY_RE.fullmatch(summary)
                    or _DATED_MESSAGES_SUMMARY_RE.fullmatch(text)
                    or _INLINE_EMAIL_SUMMARY_RE.fullmatch(text))
    if match := _RECENT_RE.match(text):
        suffix = text[match.end():].strip()
        complete = re.fullmatch(
            r"(?:(?:across|in)\s+(?:all\s+)?(?:my\s+)?apps)?"
            r"(?:\s*(?:today|yesterday|lately|this\s+week))?", suffix, re.I) is not None
    if match := _PEOPLE_QUERY_RE.match(text):
        suffix = text[match.end():].strip()
        # Quoted names and one-word/capitalized multiword names are literal
        # filters; arbitrary trailing prose is not consumed as a person's name.
        name = r'''(?:"[^"\n]+"|'[^'\n]+'|[A-Za-z'’-]+(?:\s+[A-Z][a-z'’-]+){0,2})'''
        complete = not suffix or re.fullmatch(r"(?i:named|called)\s+" + name, suffix) is not None
    return rule_route(text) if complete else None


def _complete_reminder_clause(clause: str) -> RouteDecision | None:
    """Recognize complete clause shapes before a reminder compound gets tools.

    Retrieval and substring rule matches cannot establish a separate action.
    The generic compound router remains available for other request types.
    """
    from service.tasks.compiler import (compile_reminder_create, compile_message_send, compile_email_send,
                                        defaulted_time_passed, repeating_reminder)
    from service.workflows.reads import _calendar_read_args
    if plan := compile_reminder_create(clause):
        # "tonight" said after 8pm has no default hour left to bind, and
        # "every night" is a repeat a one-off reminder cannot hold.
        if plan.status != "ready" or defaulted_time_passed(plan) or repeating_reminder(plan):
            return None
        decision = _mk_scoped(["add_reminder"], "complete typed reminder clause",
                              force="add_reminder", light=False)
        decision.required_tool_groups = (frozenset({"add_reminder"}),)
        decision.reminder_action = "create"
        decision.tool_argument_bindings = {"add_reminder": {
            "title": plan.subject.value, "when_iso": plan.temporal.absolute_iso, "kind": "reminder"}}
        return decision
    if device := _compound_device_write(clause):
        return _finalize(device, clause)
    if names := {name for name, pattern in _DEVICE_REQUESTS if pattern.fullmatch(clause.strip())}:
        return _finalize(rule_route(clause), clause)
    if (args := _calendar_read_args(clause, "")) is not None:
        return _mk_direct([("get_upcoming", args)], "complete calendar companion read")
    if read := _complete_companion_read(clause):
        return _finalize(read, clause)
    for compiler, name in ((compile_message_send, "send_message"), (compile_email_send, "send_email")):
        if plan := compiler(clause):
            if plan.status != "ready":
                return None
            recipient = str(plan.recipient.value)
            literal = bool(re.fullmatch(r"\+?\d[\d ()-]{5,}\d|[^\s@]+@[^\s@]+", recipient))
            bindings = {"text" if name == "send_message" else "body": plan.subject.value}
            if name == "send_email":
                bindings["subject"] = plan.parameters["email_subject"].value
            if plan.temporal.absolute_iso:
                name = "schedule_send"
                bindings = {"channel": "message" if plan.intent == "message.send" else "email",
                            "body": plan.subject.value, "when": plan.temporal.absolute_iso,
                            **({"subject": plan.parameters["email_subject"].value}
                               if plan.intent == "email.send" else {})}
            if literal:
                bindings["to"] = recipient
            tools = [name] if literal else ["lookup_contact", name]
            decision = _mk_scoped(tools, "complete typed outbound companion clause", light=False, multi=True)
            decision.required_tool_groups = tuple(frozenset({tool}) for tool in tools)
            decision.tool_argument_bindings = {name: bindings}
            if not literal:
                decision.tool_argument_bindings["lookup_contact"] = {"name": recipient}
                # Trusted execution metadata, never an argument passed to a
                # tool. The loop must verify an actual matching lookup result
                # before the named destination can reach outbound approval.
                bindings["_recipient_lookup"] = {"name": recipient, "channel": plan.channel.value}
            return decision
    if re.fullmatch(
            r"(?:please\s+|(?:can|could|would)\s+you\s+)?"
            r"(?:show|check|list)\s+(?:my|the)\s+reminders?"
            r"(?:\s+(?:today|tomorrow|tonight))?[.!?\s]*", clause, re.I):
        return _finalize(rule_route(clause), clause)
    return None


async def _reminder_compound_boundary(text: str, request: _WebRequest) -> RouteDecision | None:
    """One local reminder authorization check before any routing shortcut.

    Source denials subtract authority; they never excuse an unconsumed positive
    clause. Public-source workflows retain their existing scoped parser.
    """
    from service.tasks.compiler import reminder_request_clauses, compile_task
    clauses = reminder_request_clauses(text)
    if len(clauses) == 1:
        return None
    if (no_web := _no_web_public_write_decision(text, request)) is not None:
        return no_web  # Independently authored local continuation was consumed.
    if (request.allowed or request.inherited or request.clarification
            or request.standalone_offer or request.confirmed_local_request or request.delivery_cancelled):
        # Delegate only text actually retained by the public-workflow parser.
        # A recognized source/continuation must not hide a discarded third
        # clause. Coordinated words inside the retained source remain its query.
        retained = [request.source, *(clause.text for clause in request.continuations),
                    *(clause.text for clause in request.presentations)]
        if request.delivery:
            retained.append(request.delivery.text)
        normalize = lambda value: " ".join(value.casefold().split()).strip(" .!?,;*_")
        if clauses and all(any(normalize(clause) in normalize(part) for part in retained)
                           for clause in clauses):
            return None
    # Only complete denial clauses are constraints, not arbitrary text around
    # a negative keyword. Retain the original request for downstream exclusions.
    positive = tuple(clause for clause in clauses if not re.fullmatch(
        rf"(?:{_TOOL_REJECTION_RE.pattern})(?:\s+events?)?[.!?\s]*", clause, re.I))
    if len(positive) == 1:
        return None  # A single ordinary reminder plus understood constraints.
    receipt = compile_task(text)
    if (receipt is not None and receipt.intent == "reminder.create"
            and receipt.status == "ready" and "notify_request" in receipt.parameters
            and (notification := rule_route(text)) is not None):
        return _finalize(notification, text, web_request=request)
    if (complete := await _compound_route(text, clauses=positive,
                                         web_request=request, strict_reminder=True)) is not None:
        _apply_calendar_exclusion(complete, text)
        _apply_reminder_exclusion(complete, text)
        return complete
    from service.tools.registry import REGISTRY
    decision = _mk("agent", reason="unresolved reminder task clauses -> clarify before effects")
    decision._reminder_clarification = True
    decision.tool_subset = []
    decision.resolved_request = (text + '\n\nNo reminder or other action has happened. '
        'Ask a specific clarification about the reminder subjects, dates or additional actions '
        'in the request above. Preserve every requested item. Historical memories do not '
        'supply the subject, date or current status of this request.')
    decision.forbidden_tools = frozenset(REGISTRY)
    return _pin_web_decision(decision) if request.opted_out else decision


def _priority_read(text: str) -> RouteDecision | None:
    from service.workflows.workflow20 import attention_read, priority_read
    source, policy_forbidden = _private_read_policy(text)
    attention = attention_read(source)
    read = attention or priority_read(source)
    if read is None:
        return None
    tools = list(read.tools)
    excluded = {"email": "view_emails", "messages": "view_messages",
                "calendar": "get_upcoming", "notes": "search_notes", "reminders": "search_reminders"}
    args = dict(read.bindings["collect_task_evidence"])
    for name, tool in excluded.items():
        if tool in policy_forbidden:
            args[f"include_{name}"] = False
    if "view_chats" in policy_forbidden:
        # It reads the picked chat apps with Messages, under the same flag.
        args["include_messages"] = False
    bindings = {"collect_task_evidence": args}
    decision = _mk_scoped(tools, "source-grounded personal priorities",
                          multi=True, after=frozenset(tools), light=False)
    decision.verified_results_only = True
    decision.required_tool_groups = read.groups
    decision.tool_argument_bindings = bindings
    decision.direct_calls = [(tool, bindings[tool]) for tool in tools]
    decision.forbidden_tools |= policy_forbidden
    decision.strict_read_limits = {"collect_task_evidence": 1}
    if attention:
        decision.resolved_request = (text + "\n\nRead the selected current sources once (mail, messages, notes, reminders). "
            "Identify actual requests, unresolved decisions, deadlines and account/security alerts using exact source quotes/IDs. "
            "Unread state and a human-looking sender name do not establish importance. "
            "Promotions, newsletter invitations and list footers are not personal obligations. "
            "Keep outgoing promises and other people's responsibilities distinct. "
            "Cover every selected source or explicitly state its unavailable/omitted coverage; "
            "an empty Messages result says nothing about Mail, Notes or Reminders. Use reference_time as today's captured clock, "
            "not task_window or cache publication time. State absolute source dates; qualify relative deadlines "
            "without an authenticated original timestamp. Never invent urgency or claim an action was performed.")
        return decision
    decision.resolved_request = (text + "\n\nUse the current source results to suggest priorities. "
        "Use collect_task_evidence once before narration. Its window describes task due dates and Calendar occurrences, "
        "not communication receipt dates. Preserve every excluded source. "
        "Use the requested upcoming window and separately labelled overdue and undated reminders. "
        "Notes are background evidence, not proof of current task status. "
        "Ground each suggestion in an exact source quote/ID, keep outgoing promises, other people's requests and cancellations distinct, "
        "and qualify ownership/deadlines when unknown. reference_time is today's captured clock; task_window is the target. "
        "State absolute dates, retaining source local dates rather than relabelling them yesterday/today/tomorrow. "
        "Only real original timestamps can anchor relative dates; Mail receipt time and Notes edits cannot. "
        "Preserve missing-data/omission limitations; never invent urgency or claim a task was scheduled.")
    return decision


def _meeting_plan(text: str) -> RouteDecision | None:
    """Offer checked personal proposals without silently sending invitations."""
    value = mask_quoted(text)
    if not re.match(r"\s*(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:plan|schedule|book|block|create|add)\b", value, re.I):
        return None
    if not re.search(r"\b(?:meeting|private\s+(?:calendar\s+)?block)\b", value, re.I):
        return None
    # Separate actions and negative/conditional instructions need the complete
    # ordinary interpreter. This shortcut must not discard another clause.
    if re.search(r"\b(?:send|text|email|message|draft|reply|remind|files?|notes?|"
                 r"weather|Safari|battery|clipboard|volume|unless|if|without|"
                 r"don'?t|do\s+not|never)\b|[;\n]|\b(?:and|then|also)\b", value, re.I):
        return None
    # Fully consume a small planning grammar. Unrecognized qualifiers must
    # retain the ordinary interpreter's complete source/action selection.
    prefix = r"(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?(?:plan|schedule|book|block|create|add)\s+"
    duration = r"(?:\d+\s*(?:minutes?|mins?|hours?|hrs?))"
    name = r"[A-Za-z][A-Za-z'’-]*(?:\s+[A-Za-z][A-Za-z'’-]*){0,2}"
    when = r"(?:today|tomorrow|tonight|(?:this|next)\s+(?:week|month|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday))"
    clock = r"(?:\d{1,2}(?::\d{2})?\s*(?:AM|PM)|noon|midnight)"
    event_kind = r"(?:test|exam|midterm|final|meeting|event|appointment|class|lecture|lab|lunch|dinner|breakfast)"
    reference = rf'after\s+(?:(?:my|the|this|that)\s+(?:{name}\s+)?{event_kind}|lunch|dinner|breakfast|"…")(?:\s+{when})?'
    clause = rf'(?:with\s+{name}|inviting\s+{name}|that\s+invites\s+{name}|{when}|at\s+{clock}|for\s+{duration}|{reference}|titled\s+"…")'
    subject = rf"(?:(?:a|an)\s+)?(?:private\s+(?:calendar\s+)?block(?:\s+for\s+(?:a\s+)?)?)?(?:{duration}\s+)?(?:meeting)?"
    if not re.fullmatch(rf"\s*{prefix}{subject}(?:\s+{clause})*[.!?\s]*", value, re.I):
        return None
    if re.search(r"\b(?:web|news|internet|public|using|based|lock|screen|open|launch|play|check|search|checking|restarting|agrees|agreed|accepts|confirms)\b", value, re.I):
        return None
    tools = ["plan_meeting", "get_upcoming", "find_free_time"]
    from service.router.common_claims import plain_timed_add
    plain_add = plain_timed_add(value)
    if plain_add:
        # "add a meeting with Sam tomorrow at 3pm" names a time and asks for no
        # invitation or search: a plain calendar add is on the menu too. The
        # add tool keeps its own confirmation policy.
        tools = ["add_calendar_event", "get_upcoming", "plan_meeting"]
    from service.tools.schedule_extras import _private_block_request
    private_creation = _private_block_request(text)
    if private_creation:
        tools.append("commit_private_meeting")
    decision = _mk_scoped(tools, "checked private meeting proposal; invitations unsupported",
                          expect=False, multi=True, light=False)
    # A forced obligation would suppress a legitimate missing-input question.
    # The guarded tool independently requires a complete proposal, host intent,
    # exact approval and refreshed Calendar evidence before any write.
    decision.forbidden_tools |= frozenset({"send_email", "send_message", "schedule_send",
        "draft_email", "draft_message", "add_reminder", "update_event", "cancel_event", "add_calendar_event"})
    if plain_add:
        decision.forbidden_tools -= frozenset({"add_calendar_event"})
    if not private_creation:
        decision.forbidden_tools |= frozenset({"commit_private_meeting"})
    creation_guidance = (
        "Only a ready proposal's exact commit_args may be passed to commit_private_meeting; "
        "its complete private-block preview requires interactive approval before creation. "
        if private_creation else
        "This route can propose a private block but cannot create it or send invitations; explain that limit. ")
    decision.resolved_request = (text + "\n\nUse plan_meeting for a checked private proposal. "
        "Ask for missing duration, title, exact date/time or bounded reference-event period; never invent them. "
        "Use the reference event's real end, not its displayed start. Invitations and other attendees' "
        "availability are unsupported; disclose this and ask before substituting a private block. "
        + creation_guidance +
        "A proposal is not a reservation: refresh planning "
        "after changes or a delay, and never claim an event was added without a successful effect receipt.")
    return decision


def _personal_arrival_intent(text: str) -> bool:
    """Classify arrival requests without guessing any destination or time."""
    value = text.strip()
    return bool(re.match(
            r"(?:(?:please|can you|could you)\s+)?(?:"
            r"(?:when|what\s+time|how\s+early)\s+(?:should\s+(?:I|we)|do\s+I(?:\s+need\s+to)?)\s+(?:leave|depart|head\s+out)\b|"
            r"(?:plan|schedule)\s+(?:me\s+(?:to\s+go|a\s+trip)|"
            r"(?:my\s+)?(?:arrival|drive|trip))\b|"
            r"work\s+backwards?\s+from\s+(?:my\s+)?arrival\s+deadline\b|"
            r"(?:get|take)\s+me\s+(?:to\b|there\b)|I\s+need\s+to\s+(?:arrive|be)\b)", value, re.I)
        and re.search(r"\b(?:by|arriv\w*|reach|SFO|airport|traffic)\b", value, re.I))


def _arrival_zone() -> str:
    """The zone a drive ends in: this computer's own, since nobody drives out of it by much.
    "" when it can't be told; the model then asks instead of the shortcut guessing."""
    try:
        from service.attention.detectors import local_timezone
        return local_timezone() or ""
    except Exception:  # noqa: BLE001
        return ""


def _arrival_plan(text: str) -> RouteDecision | None:
    """Keep personal arrival planning on the checked travel boundary.

    Unresolved fields and compound instructions remain visible for clarification;
    they never turn into public searches or an authorization to open Maps.
    """
    value = text.strip()
    if not _personal_arrival_intent(value):
        return None
    complete = re.fullmatch(
        r"(?:please\s+)?plan\s+(?:my\s+)?arrival\s+at\s+(?P<destination>(?-i:[A-Z]{3})|[\w .'-]{2,60}?\bairport)"
        r"\s+from\s+(?P<origin>[^\n;!?]+?)\s+by\s+"
        r"(?P<deadline>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)"
        r"(?:\s+with\s+(?:a\s+)?(?P<buffer>\d+)[ -]minute\s+buffer)?[.!?]?", value, re.I)
    args = None
    if complete:
        origin = complete['origin'].strip()
        buffer = int(complete['buffer'] or 0)
        # The native tool validates address and deadline identity. Home is not
        # an address and must never become a measured-current-location request.
        if (re.fullmatch(r"\d+[A-Za-z]?[A-Za-z0-9 .,'/-]{1,180}",origin)
                and not re.search(r"\b(?:and|then|unless|if|after|before|open|launch|"
                                  r"send|text|email|create|add|delete|remove|cancel|"
                                  r"save|write|lock|set|play|remind)\b", origin, re.I)
                and 0 <= buffer <= 180):
            args = {'destination': complete['destination'], 'origin': origin,
                    'arrive_by': complete['deadline'], 'timezone': _arrival_zone(),
                    'buffer_minutes': buffer}
            if not args['timezone']:
                args = None
    tools = ['route_to_arrive'] if args else []
    decision = _mk_scoped(tools, 'personal arrival planning; exact fields required', light=False,
                          expect=bool(args))
    from service.tools.registry import REGISTRY
    decision.forbidden_tools = frozenset(set(REGISTRY) - set(tools))
    decision.direct_calls = []
    decision.force_first_tool = None
    if args:
        decision.tool_argument_bindings = {'route_to_arrive': args}
        decision.required_tool_groups = (frozenset({'route_to_arrive'}),)
    decision.resolved_request = (text + '\n\n' + (
        'Use only the checked expected-traffic arrival tool with these exact fields. '
        'If unavailable, say no departure estimate was computed. Return its Maps link; opening Maps is a separate action.'
        if args else
        'Clarify the exact origin address (home is not current location), destination, arrival date/time, '
        'timezone and buffer before calculating. Preserve every time constraint and any additional requested action. '
        'Ask whether an unspecified time means arrival or departure. Do not infer a home address or a nearest-future clock. '
        'No travel estimate or Maps activation has happened.'))
    return decision


def _guard_scheduled_cancel(decision: RouteDecision, original_text: str) -> RouteDecision:
    """Restrict queue cancellation using this public call's current prompt."""
    read, cancel = "list_scheduled_sends", "cancel_scheduled_send"
    envelope = _scheduled_send_review(original_text)
    target = envelope.tool_argument_bindings.get(cancel) if envelope else None
    # A discovered name, a classifier guess or a previous turn cannot grant
    # effect authority. Keep the existing successful-read prerequisite intact;
    # this guard never adds a capability or repairs missing argument bindings.
    authorized = (
        target is not None and set(target) == {"id"}
        and decision.tool_argument_bindings.get(read) == target
        and decision.tool_argument_bindings.get(cancel) == target
        and decision.force_first_tool == read
        and frozenset({read}) in decision.required_tool_groups
        and read not in decision.forbidden_tools
        and (decision.tool_subset is None or read in decision.tool_subset)
        and not any(name == cancel for name, _ in decision.direct_calls)
    )
    if authorized:
        return decision
    decision.forbidden_tools |= frozenset({cancel})
    if decision.tool_subset is not None:
        decision.tool_subset = [name for name in decision.tool_subset if name != cancel]
    decision.direct_calls = [(name, args) for name, args in decision.direct_calls if name != cancel]
    if decision.force_first_tool == cancel:
        decision.force_first_tool = None
    decision.tool_argument_bindings = {
        name: args for name, args in decision.tool_argument_bindings.items() if name != cancel}
    decision.conditional_tools = tuple(
        item for item in decision.conditional_tools if cancel not in item[:2])
    # An empty obligation stays unsatisfied: stripping a forbidden action must
    # not turn an incomplete request into apparent completion.
    decision.required_tool_groups = tuple(group - {cancel} for group in decision.required_tool_groups)
    decision.narration_after -= frozenset({cancel})
    decision.strict_read_limits = {
        name: limit for name, limit in decision.strict_read_limits.items() if name != cancel}
    return decision


def _guard_explicit_sources(decision: RouteDecision, text: str) -> RouteDecision:
    """An excluded source stays excluded after clause merging and retrieval.

    A host-bound evidence read may retain other sources, but an unbound
    aggregate or opaque tool cannot be an escape around the exclusion.
    """
    from service.knowledge_intent import knowledge_envelope
    unowned_history = (is_retrospective_communication_question(text)
                       and _history_read_contract(text) is None)
    if unowned_history:
        # The inherited public owner already classified and bound its query.
        # Subtract everything else without classifying twice or constructing
        # a positive fallback from an unscoped/generic decision.
        from service.tools.registry import REGISTRY
        public = (decision.tool_argument_bindings.get('web_search', {}).get('query')
                  and 'web_search' in (decision.tool_subset or ())
                  and 'web_search' not in decision.forbidden_tools)
        allowed = ({'web_search'} if public else
                   set(_inherited_history_reads(text, decision.tool_subset)))
        forbidden, bindings = frozenset(set(REGISTRY) - allowed), {}
    else:
        forbidden = bindings = None
    # The shared grammar already confines these requests to knowledge tools
    # (or no tools for clarification). Their titles/bodies are literal data,
    # including unquoted source-policy words, just as at the main entry point.
    if knowledge_envelope(text) is not None:
        return decision
    policy_text = _normalize_source_apostrophes(_routing_quote_mask(_without_message_body(text)))
    remainder, excluded = _private_read_policy(policy_text)
    policy_prefix = re.match(r'^\s*' + _PRIVATE_SOURCE_DENIAL_TEXT + r'(?=$|[\s,;])', policy_text, re.I)
    prefixed_knowledge = False
    if policy_prefix:
        tail = re.sub(r'^[\s,;]*', '', policy_text[policy_prefix.end():])
        tail = re.sub(r'^(?:and|but)\s+', '', tail, flags=re.I)
        prefixed_knowledge = knowledge_envelope(tail) is not None
    if prefixed_knowledge or (excluded and knowledge_envelope(remainder) is not None):
        # The whole-request knowledge grammar did not authorize this compound
        # instruction. Do not let retrieval turn its source restriction into
        # unrelated private reads or grant a partial knowledge action.
        from service.tools.registry import REGISTRY
        clarification = _mk('general', reason='clarify source policy and knowledge request')
        clarification.tool_subset = []
        clarification.forbidden_tools = frozenset(REGISTRY)
        clarification.resolved_request = text + (
            '\n\nNo action or private read has happened. Clarify the complete '
            'knowledge instruction while preserving the source restriction.')
        return clarification
    # Detect the complete source-policy envelope without reclassifying ordinary
    # web requests. Keep these triggers aligned with routing_guard_contract.
    if not (unowned_history or explanation_remainder(text) == '' or excluded or _calendar_is_excluded(policy_text) or _reminder_is_excluded(policy_text)
            or _notes_todo_destination_is_excluded(policy_text)
            or re.search(r"\bwithout\s+(?:opening|checking|reading)\s+(?:my\s+|the\s+)?inbox\b",
                         policy_text, re.I)):
        return decision
    if not unowned_history:
        forbidden, bindings = routing_guard_contract(text)
    forbidden = set(forbidden)
    if (not unowned_history and decision.isolated_public_query and not _classify_web_request(text).opted_out
            and decision.tool_argument_bindings.get('web_search') == {'query':decision.isolated_public_query}
            and ('web_search', {'query':decision.isolated_public_query}) in decision.direct_calls):
        forbidden.discard('web_search')
    source_tools = {"email": "view_emails", "messages": "view_messages",
                    "calendar": "get_upcoming", "notes": "search_notes", "reminders": "search_reminders"}
    for name, supported in (("collect_task_evidence", set(source_tools)),
                            ("daily_brief", {"calendar", "reminders", "email", "messages"})):
        # These built-ins honor per-source flags. Only trusted route bindings,
        # never a model's proposed flags, can exempt an aggregate from the ban.
        if name not in decision.tool_argument_bindings:
            continue
        aggregate = decision.tool_argument_bindings[name]
        if all(aggregate.get(f"include_{source}") is False
               for source, tool in source_tools.items() if source in supported and tool in forbidden):
            forbidden.discard(name)
    decision.forbidden_tools |= frozenset(forbidden)
    blocked = decision.forbidden_tools
    if decision.tool_subset is not None:
        decision.tool_subset = [name for name in decision.tool_subset if name not in blocked]
    elif decision.needs_tools:
        from service.tools.registry import routable_tool_names
        decision.tool_subset = sorted(routable_tool_names() - blocked)
    decision.direct_calls = [(name, {**args, **bindings.get(name, {})})
                             for name, args in decision.direct_calls if name not in blocked]
    decision.required_tool_groups = tuple(group - blocked for group in decision.required_tool_groups
                                          if group - blocked)
    decision.narration_after -= blocked
    decision.conditional_tools = tuple(item for item in decision.conditional_tools
                                       if not blocked.intersection(item[:2]))
    decision.tool_argument_bindings = {
        name: {**decision.tool_argument_bindings.get(name, {}), **bindings.get(name, {})}
        for name in set(decision.tool_argument_bindings) | set(bindings)
        if name not in blocked and name in (decision.tool_subset or ())}
    if decision.force_first_tool in blocked:
        decision.force_first_tool = None
        decision.expect_tool_first = bool(decision.required_tool_groups)
    if decision.needs_tools and not decision.tool_subset:
        decision.needs_tools = False
        decision.expect_tool_first = False
    return decision


def _named_time_claim(text: str) -> RouteDecision | None:
    from service.calendar_time_intent import named_calendar_time
    from service.tools.registry import REGISTRY
    intent = named_calendar_time(text)
    if intent is None:
        return None
    if intent.supported and intent.personal and not intent.no_calendar:
        decision = _verified_private_read([('get_upcoming', intent.calendar_args())],
                                           'complete named Calendar time read', text)
        decision.tool_argument_bindings['get_upcoming'] = intent.calendar_bindings()
        decision.forbidden_tools = frozenset(set(REGISTRY) - {'get_upcoming'})
        return decision
    if intent.supported and not intent.personal and intent.public_provenance and not intent.no_web:
        # A simple public noun phrase can still be a stable concept or need
        # disambiguation. Offer the exact public lookup without forcing it.
        decision = _mk('agent', tools=True, source='default',
                       route_source='named_time_interpretation',
                       reason='public named time interpretation', expect_tool_first=False)
        decision.tool_subset = ['web_search']
        decision.tool_argument_bindings = {'web_search': {'query': intent.query}}
        decision.resolved_request = text
        decision.isolated_public_query = intent.query
        decision.verified_results_only = True
        decision.strict_read_limits = {'web_search': 1}
        decision.forbidden_tools = frozenset(set(REGISTRY) - {'web_search'})
        return _pin_web_decision(decision)
    decision = _mk('general', reason='clarify named event time and source')
    decision.tool_subset = []
    decision.forbidden_tools = frozenset(REGISTRY)
    decision.resolved_request = text + ('\nClarify the event, Calendar source or supported date range. '
        'No source has been read. Respect the source exclusions; do not infer a time.')
    return decision


def _assistant_read_claim(text: str) -> RouteDecision | None:
    """Complete personal questions precede generic chat and current-web rules."""
    if (history_reads := _history_read_contract(text)) is not None:
        from service.tools.registry import REGISTRY
        decision = _mk('agent' if history_reads else 'general', tools=bool(history_reads),
                       reason='whole retrospective communication question; existing reads only',
                       expect_tool_first=False)
        decision.tool_subset = history_reads
        decision.forbidden_tools = frozenset(set(REGISTRY) - set(history_reads))
        decision.resolved_request = text
        return decision
    if (explanation := _explanation_clause_contract(text)) is not None:
        from service.tools.registry import REGISTRY
        allowed, bindings = explanation
        forbidden, bindings = routing_guard_contract(text)
        allowed = [name for name in allowed if name not in forbidden]
        decision = _mk('agent' if allowed else 'general', tools=bool(allowed),
                       reason='complete explanation clauses; only independently authored capability')
        decision.tool_subset = allowed
        decision.tool_argument_bindings = bindings
        decision.forbidden_tools = forbidden
        decision.resolved_request = text
        if not allowed and explanation_remainder(text):
            decision.resolved_request += ('\nClarify the unsupported independent clause; '
                'the explanation itself needs no source read or action. Nothing has been performed.')
        return decision
    if (named := _named_time_claim(text)) is not None:
        return named
    decision = _priority_read(text)
    if decision is None and (compound := _priority_context_claim(text)) is not None:
        return compound
    source, _ = _private_read_policy(text)
    if decision is None and _tomorrow_agenda_args(source) is not None:
        decision = _strict_private_read_decision(text)
    if decision is None:
        return None
    request = _classify_web_request(text)
    return _finalize(decision, text, web_request=replace(
        request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
        public_reference=False, inherited=False, clarification=None))


# Presence and complete acceptance are deliberately different. An unfamiliar
# verb after a private-source declaration cannot make its text a public query.
_CONTEXT_REPORT = r"(?:says?|said|reads?|states?|contains?|mentions?|describes?|reports?|refers?|shows?|indicates?|has|have)\b"
_CONTEXT_HEAD = (r"(?:(?:the|my|our|this|that|an?)\s+" + _PRIVATE_SOURCE_NAME + r"\b|"
                 + _PRIVATE_SOURCE_NAME + r"\s*[:=|]|"
                 + _PRIVATE_SOURCE_NAME + r"\s+(?=" + _CONTEXT_REPORT + r")|"
                 r"(?:I|we)\b(?!\s+(?:(?:want|need)|would\s+like)\s+you\s+to\b)"
                 r"(?=[^.!?;,\n]*\b" + _PRIVATE_SOURCE_NAME + r"\b))")
_CONTEXT_PREFIX = r"(?:(?:and|then|also)\s+)*" + _CONTEXT_HEAD
_CONTEXT_BOUNDARY = r"(?:^|[.!?;,\n:()—–|&-]|\b(?:and|then|also|but|because|since|or)\b)\s*"
_CONTEXT_PRESENCE = _CONTEXT_BOUNDARY + _CONTEXT_PREFIX
# Unquoted structured carriers remain data even without a clause delimiter.
_STRUCTURED_CONTEXT = r'[\[{]'


def _context_authority_mask(text: str) -> str:
    # Markdown decoration is presentation, never a way to hide a source label.
    return re.sub(r'[*_#>]', ' ', _routing_quote_mask(text))


def _supplied_context_clause(clause: str) -> bool:
    try:
        if isinstance(json.loads(clause.strip()), (dict, list)):
            return True  # A supplied data carrier grants no source/effect authority.
    except ValueError:
        pass
    shape = _ROUTING_QUOTED_SPAN_RE.sub('QUOTED_CONTEXT', clause)
    return bool(re.fullmatch(
        r"\s*(?:(?:and|then|also)\s+)*(?:(?:(?:the|my|our|this|that|an?)\s+)?" + _PRIVATE_SOURCE_NAME +
        r"(?:\s+(?:says|say|said|reads|read)\s*[:,]?\s*|\s*[:=|]\s*)QUOTED_CONTEXT|"
        r"I\s+have\s+(?:an?\s+)?" + _PRIVATE_SOURCE_NAME + r"(?:\s+(?:saying|that\s+says)\s+QUOTED_CONTEXT)?)"
        r"[.!?;\s]*", shape, re.I))


def _context_text_only(text: str, *, clarify: bool = False) -> RouteDecision:
    from service.tools.registry import REGISTRY
    decision = _mk('general', reason='supplied context grants no tool authority')
    decision.tool_subset = []
    decision.forbidden_tools = frozenset(REGISTRY)
    decision.resolved_request = text + ('\nClarify the separate requested actions; no source was read or action performed.'
                                       if clarify else '\nRespond to the supplied context without reading sources or performing actions.')
    return decision


def _priority_context_claim(text: str) -> RouteDecision | None:
    """Keep typed priority, supplied context and public lookup authority apart.

    This consumes only complete, independent read clauses. Unresolved context
    compounds clarify without tools rather than exporting the whole prompt.
    Query bytes come from a public clause, never from the whole compound or
    from quoted mail. Finalize each owner before combining its frozen reads.
    """
    source = text
    _, policy_forbidden = _private_read_policy(_routing_quote_mask(text))
    masked = _context_authority_mask(source)
    boundaries = list(re.finditer(
        r"[.!?;\n]+(?:\s+|$)|\s+(?:and\s+then|and|then|also)\s+"
        r"(?=(?:search\s+the\s+web|what\s+(?:should|is|are)|look\s+up)\b|" + _CONTEXT_PREFIX + r")|"
        r"\s+(?:because|since)\s+(?=" + _CONTEXT_PREFIX + r")|"
        r",\s*(?=" + _CONTEXT_PREFIX + r")", masked, re.I))
    clauses, start = [], 0
    for boundary in boundaries:
        # Retain sentence punctuation in the public query's original span.
        end = boundary.end() if boundary.group()[0] in '.!?;\n' else boundary.start()
        if clause := source[start:end].strip():
            clauses.append(clause)
        start = boundary.end()
    if clause := source[start:].strip():
        clauses.append(clause)
    has_context = bool(re.search(_CONTEXT_PRESENCE, masked, re.I)
                       or re.search(_STRUCTURED_CONTEXT, masked))
    has_priority = any(_priority_read(clause) for clause in clauses)
    if not has_context and (len(clauses) < 2 or not has_priority):
        return None
    if has_context and not has_priority:
        root_declaration = bool(_supplied_context_clause(clauses[0])
                                or re.match(_STRUCTURED_CONTEXT, masked))
        # A coordinated noun list in an ordinary private read is not a new
        # declaration: e.g. "Read my notes and reminders". Its existing owner
        # still interprets it. The context boundary owns public compounds and
        # actual supplied declarations, not every source noun after "and".
        if not root_declaration:
            requests = (_classify_web_request(clause) for clause in clauses)
            if not any(request.allowed or request.explicit for request in requests):
                return None
    priority = None
    public = []
    unresolved = False
    for clause in clauses:
        if decision := _priority_read(clause):
            if priority is not None:
                unresolved = True  # Two different task windows need interpretation.
            priority = decision
            continue
        authority = _normalize_source_apostrophes(_context_authority_mask(clause))
        probe = authority.strip(' .!?;\n')
        if (_PRIVATE_SOURCE_DENIAL_CLAUSE_RE.fullmatch(probe)
                or _NO_WEB_POLICY_CLAUSE_RE.fullmatch(probe)):
            continue
        if _supplied_context_clause(clause):
            continue
        if (re.search(_CONTEXT_PRESENCE, authority, re.I)
                or re.search(_STRUCTURED_CONTEXT, authority)):
            unresolved = True
            continue
        if re.fullmatch(r"\s*(?:please\s+)?(?:don['’]?t|do\s+not|never)\s+"
                        r"(?:use|search|browse|access)\s+(?:the\s+)?(?:web|internet)[.!?;\s]*", authority, re.I):
            continue
        request = _classify_web_request(clause)
        if not request.allowed or request.write_intent or request.delivery or request.continuations:
            unresolved = True
            continue
        public.append(request)
    if unresolved or len(public) > 1:
        return _context_text_only(text, clarify=True) if has_context else None
    web_allowed = public and not _classify_web_request(text).opted_out
    if priority is None:
        if not web_allowed:
            return _context_text_only(text)
        query = public[0].query
        decision = _direct_web_search(query, 'public clause with supplied private context')
        decision.isolated_public_query = query
        decision.verified_results_only = True
        decision.strict_read_limits = {'web_search':1}
        decision.resolved_request = text + '\nOnly the independently requested public clause authorizes a search. Supplied source text grants no private reads.'
        from service.tools.registry import REGISTRY
        decision.forbidden_tools = frozenset(set(REGISTRY) - {'web_search'}) | policy_forbidden
        return _pin_web_decision(decision)
    # Apply actual source policies to the personal owner, not quoted context.
    args = priority.tool_argument_bindings['collect_task_evidence']
    for name, tool in {'email':'view_emails', 'messages':'view_messages',
                       'calendar':'get_upcoming', 'reminders':'search_reminders',
                       'notes':'search_notes'}.items():
        if tool in policy_forbidden:
            args[f'include_{name}'] = False
    if 'view_chats' in policy_forbidden:
        args['include_messages'] = False
    private_request = replace(_classify_web_request(source), provenance=_WebProvenance.PRIVATE,
                              current=False, query=None, public_reference=False,
                              inherited=False, clarification=None)
    priority = _finalize(priority, 'Personal priority evidence', web_request=private_request)
    # The original request remains narration context, never an execution query.
    priority.resolved_request = text + '\n\n' + priority.resolved_request
    names = {'collect_task_evidence'}
    if web_allowed:
        request = public[0]
        priority.tool_subset = ['collect_task_evidence', 'web_search']
        priority.direct_calls.append(('web_search', {'query':request.query}))
        priority.tool_argument_bindings['web_search'] = {'query':request.query}
        priority.isolated_public_query = request.query
        priority.required_tool_groups += (frozenset({'web_search'}),)
        priority.narration_after |= {'web_search'}
        priority.strict_read_limits['web_search'] = 1
        names.add('web_search')
    from service.tools.registry import REGISTRY
    priority.forbidden_tools = frozenset(set(REGISTRY) - names) | policy_forbidden
    if 'web_search' in names:
        _pin_web_decision(priority)
    return priority


async def route(text: str, *,
                last_user: str | None = None,
                recent_users: list[str] | None = None,
                last_assistant: str | None = None,
                last_tools: str | None = None,
                test_mode: bool = False,
                allow_skill_context: bool = True,
                allow_profile_context: bool = True) -> RouteDecision:
    original_text = text
    # Routing itself may inspect installed skills and the saved goals. Apply
    # the host boundary before either loader, rather than waiting for inference
    # prompt assembly. Literal envelopes carry data, not skill triggers.
    from service.knowledge_intent import knowledge_envelope
    from service.inference.remote_policy import remote_only_profile
    literal = knowledge_envelope(text) is not None or _scheduled_send_review(text) is not None
    allow_profile_context = allow_profile_context and not test_mode and not literal
    allow_skill_context = (allow_skill_context and not test_mode and not literal
                           and (remote_only_profile() is None or _remote_parity()))
    # Behavior-learning questions are claimed here, ahead of _route_impl (whose
    # body is pinned), only while behavior learning is on.
    behavior = _assistant_read_claim(text)
    if behavior is None:
        behavior = _behavior_route(text, last_user=last_user, recent_users=recent_users,
                               last_assistant=last_assistant, last_tools=last_tools)
    if behavior is None:
        behavior = _no_tool_claim(text, last_user=last_user, recent_users=recent_users,
                                  last_assistant=last_assistant, last_tools=last_tools,
                                  allow_profile_context=allow_profile_context)
    if behavior is None:
        behavior = _common_prompt_claim(text, last_user=last_user, recent_users=recent_users,
                                        last_assistant=last_assistant, last_tools=last_tools)
    decision = behavior if behavior is not None else await _route_impl(
        text, last_user=last_user, recent_users=recent_users,
        last_assistant=last_assistant, last_tools=last_tools)
    _clarify_unnamed_offer_channel(decision, text, last_assistant=last_assistant)
    _force_relative_reminder(decision, original_text)
    if allow_skill_context:
        _add_matched_skill_tools(decision, original_text)
    return _guard_explicit_sources(_guard_scheduled_cancel(decision, original_text), original_text)


def _common_prompt_claim(text: str, *, last_user: str | None, recent_users: list[str] | None,
                         last_assistant: str | None, last_tools: str | None) -> RouteDecision | None:
    """Everyday single-intent asks (timers, alarms, clock, weather, arithmetic,
    conversions, definitions, volume, email lookup) with exactly one right tool.
    The grammars are fully consumed in router/common_claims.py, so an extra
    clause or an unknown qualifier falls through to the ordinary router."""
    if last_tools and re.match(r"\s*(?:yes|yeah|yep|sure|ok|okay|no|nope)\b", text, re.I):
        return None
    from service.router import common_claims
    claim = common_claims.claim(text) or common_claims.explicit_calculation_claim(text)
    if claim is None:
        return None
    decision = _mk_scoped(list(claim.subset), claim.reason, force=claim.force,
                          expect=claim.expect, light=False)
    if claim.bindings:
        decision.tool_argument_bindings = {k: dict(v) for k, v in claim.bindings.items()}
    if claim.forbid:
        decision.forbidden_tools = frozenset(decision.forbidden_tools) | claim.forbid
    request = _classify_web_request(text, last_user, recent_users=tuple(recent_users or ()),
                                    last_assistant=last_assistant)
    if not claim.private:
        return _finalize(decision, text, web_request=request)
    decision = _finalize(decision, text, web_request=replace(
        request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
        public_reference=False, inherited=False, clarification=None))
    if claim.force and decision.force_first_tool != claim.force and claim.force != "update_event":
        # An alarm/timer sentence also looks like a reminder to the reminder
        # normalizers; the claim already decided it is not one.
        decision.tool_subset = list(claim.subset)
        decision.force_first_tool = claim.force
        decision.expect_tool_first = True
        decision.needs_tools = True
        decision.required_tool_groups = ()
        decision.conditional_tools = ()
        decision.direct_calls = []
        decision.multi_round = False
        decision.reminder_action = ""
        decision.tool_argument_bindings = {k: dict(v) for k, v in claim.bindings.items()}
        decision.forbidden_tools = frozenset(decision.forbidden_tools) | claim.forbid
    return decision


def _force_relative_reminder(decision: RouteDecision, text: str) -> None:
    """'remind me in 20 minutes to ...' names its time, so the one reminder tool
    is forced (the model computes when_iso; the loop still gates the write)."""
    from service.router import common_claims
    if (decision.force_first_tool is None and decision.tool_subset
            and "add_reminder" in decision.tool_subset
            and decision.reminder_action == "create"
            and common_claims.is_relative_reminder(text)):
        decision.force_first_tool = "add_reminder"
        decision.expect_tool_first = True


_SKILL_ADDED_UNSAFE_RE = re.compile(
    r"send_|draft|delete|cancel_event|add_calendar_event|forward_email|reply", re.I)


def _forced_write(name: str | None) -> bool:
    """A route forced to open with a write ("remember that …" -> remember):
    the request's words are the write's content, so a skill they happen to
    trigger is not being asked for. Forced READS still get skill tools."""
    if not name:
        return False
    from service.router.model_led import READ_CATEGORIES
    from service.tools.registry import REGISTRY
    tool = REGISTRY.get(name)
    return tool is None or tool.category not in READ_CATEGORIES


def _add_matched_skill_tools(decision: RouteDecision, text: str) -> None:
    """A skill whose trigger fires brings its tools into a scoped menu: skill
    triggers used to feed only the prompt, so 'turn it down' reached the model
    with 13 retrieved tools and none of mac-controls'. A trigger never adds an
    outbound, draft, delete or calendar-write tool the route did not offer.

    A forced first READ or required groups do not stop it: the extra tools
    are optional and come after the forced step, so the route's own contract
    is unchanged (a forced write does, see _forced_write). It still adds nothing to a route with no menu, to one the
    router executes itself (direct calls), or to an owned execution contract
    (argument bindings), whose tool set is the whole plan."""
    if (not decision.tool_subset or decision.direct_calls
            or decision.tool_argument_bindings or _forced_write(decision.force_first_tool)):
        return
    try:
        from service import skills
        from service.tools.registry import is_tool_routable
        from service.utterance_shape import mask_quoted
        extra: list[str] = []
        # Quoted words are content ('remember that the title is "turn it
        # down"'), never a request for the skill they happen to trigger.
        asked = mask_quoted(text or "")
        # Matched directly (not via turn_skill_names): the main turn loop owns
        # that call and withholds it from literal-envelope turns.
        for skill in skills.all_skills().values():
            if skill.error or not skill.enabled or not skill.tools or not skill.matches(asked):
                continue
            for tool in skill.tools:
                # Registered lowercased (skills/tools.py), so look it up that way:
                # a skill that wrote "Mac_Media" still brings mac_media.
                tool_name = str(tool.get("name") or "").strip().lower()
                if (tool_name and is_tool_routable(tool_name)
                        and not _SKILL_ADDED_UNSAFE_RE.search(tool_name)
                        and tool_name not in decision.forbidden_tools
                        and tool_name not in decision.tool_subset and tool_name not in extra):
                    extra.append(tool_name)
        if extra:
            decision.tool_subset = [*decision.tool_subset, *extra]
            decision.reason += " · matched skill tools offered"
    except Exception:  # noqa: BLE001 — skills are optional; never break routing
        return


def _calendar_move_request(text: str) -> bool:
    from service.router import common_claims
    return common_claims.is_calendar_move(text)


def _common_claims_no_tool(text: str, *, allow_profile_context: bool = True) -> bool:
    from service.router import common_claims
    return common_claims.is_no_tool_ask(text, allow_profile_context=allow_profile_context)


def _no_tool_claim(text: str, *, last_user: str | None, recent_users: list[str] | None,
                   last_assistant: str | None, last_tools: str | None,
                   allow_profile_context: bool = True) -> RouteDecision | None:
    """Requests whose whole answer is text: a creative piece, or a bare "send
    it" that opens a conversation. Claimed ahead of _route_impl (whose body is
    pinned) because their nouns otherwise decide the route — "compose a haiku"
    became a channel-ambiguous send with a forced Notes lookup."""
    quoted = list(_ROUTING_QUOTED_SPAN_RE.finditer(text))
    shape = _ROUTING_QUOTED_SPAN_RE.sub('QUOTED_PHRASE', text)
    if len(quoted) == 1 and re.fullmatch(
            r"\s*(?:(?:please|can\s+you|could\s+you)\s+)?"
            r"(?:(?:explain|define|describe)\s+(?:the\s+phrase\s+)?QUOTED_PHRASE|"
            r"what\s+does\s+(?:the\s+phrase\s+)?QUOTED_PHRASE\s+mean)"
            r"(?:,?\s+please)?[.!?\s]*", shape, re.I):
        # Full consumption is essential: a real second command must not be
        # swallowed. Do not finalize on quoted action words and re-arm tools.
        from service.tools.registry import REGISTRY
        decision = _mk('general', reason='explanation of quoted words, no action')
        decision.tool_subset = []
        decision.forbidden_tools = frozenset(REGISTRY)
        decision.resolved_request = text + '\nExplain the quoted phrase without performing it.'
        return decision
    if re.fullmatch(
            r"\s*(?:please\s+)?(?:explain|describe|teach\s+me)\s+"
            r"(?:how\s+to|how\s+I\s+(?:can|should))\s+"
            r"(?:prioriti[sz]e|triage|organi[sz]e|manage|sort)\s+"
            r"(?:my\s+|an?\s+|the\s+)?(?:e-?mails?|inbox|messages?|texts?)[.!?\s]*", text, re.I):
        decision = _mk("general", reason="general communication advice, no private reads")
    elif not (last_user or recent_users or last_assistant or last_tools) and _BARE_SEND_RE.match(text):
        # Nothing is drafted, so there is nothing to send. Offering the send
        # tools left the loop hunting for a message the user never wrote.
        decision = _mk("general", reason="bare send with nothing drafted -> ask what to send")
        decision.forbidden_tools = frozenset(_SEND_TOOLS | _DRAFT_TOOLS | {"schedule_send"})
    elif (decision := _creative_writing_decision(text)) is None:
        if not _common_claims_no_tool(text, allow_profile_context=allow_profile_context):
            return None
        decision = _mk("general", reason="no-tool ask (joke, translation, own name or goals) -> answer without tools")
        decision.forbidden_tools = frozenset({"web_search", "web_fetch", "http_request", "run_shell",
                                              "send_email", "send_message", "draft_email", "draft_message"})
    request = _classify_web_request(text, last_user, recent_users=tuple(recent_users or ()),
                                    last_assistant=last_assistant)
    return _finalize(decision, text, web_request=replace(
        request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
        public_reference=False, inherited=False, clarification=None))


def _clarify_unnamed_offer_channel(decision: RouteDecision, text: str, *,
                                   last_assistant: str | None) -> None:
    """A bare "yes" to "Want me to reply to Dana?" cannot pick a channel.

    The standalone-offer contract already withholds every committing outbound
    tool when the offer named no channel; say so, so the model asks rather
    than narrating the reads it was left with."""
    # Reads the offer directly: the request was classified once already, and
    # the routing contract is that it is classified exactly once.
    if (not last_assistant or decision.clarify_channel or not decision.needs_tools
            or not _CHANNEL_OUTBOUND_TOOLS <= set(decision.forbidden_tools)
            or not _web_acknowledgement(text)):
        return
    offer = _web_pending_offer(last_assistant)
    if offer is not None and offer.delivery is None and _COMPOSE_RE.search(offer.action_text):
        decision.clarify_channel = True


def _behavior_route(text: str, *, last_user: str | None, recent_users: list[str] | None,
                    last_assistant: str | None, last_tools: str | None) -> RouteDecision | None:
    """Same ordering as before: an explicit Harbor knowledge operation still wins."""
    behavior = _behavior_request(text, last_tools)
    if behavior is None or _knowledge_request(text) is not None:
        return None
    request = _classify_web_request(text, last_user, recent_users=tuple(recent_users or ()),
                                    last_assistant=last_assistant)
    return _finalize(behavior, text, web_request=replace(
        request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
        public_reference=False, inherited=False, clarification=None))


async def _route_impl(text: str, *,
                last_user: str | None = None,
                recent_users: list[str] | None = None,
                last_assistant: str | None = None,
                last_tools: str | None = None) -> RouteDecision:
    request = _classify_web_request(text, last_user, recent_users=tuple(recent_users or ()),
                                    last_assistant=last_assistant)
    if (knowledge := _knowledge_request(text)) is not None:
        return _finalize(knowledge, "Harbor knowledge operation", web_request=replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None))
    # Only the two shapes the fast paths misread: a sentence ABOUT words, and a
    # prohibition of a device action. A negated web lookup or negated notes
    # checklist has dedicated, tested handling further down and keeps it.
    if is_mention(text):
        return await _deliberate_decision(
            text, request, "the request talks about words rather than asking for an action")
    if is_prohibition(text) and any(rx.search(text) for _, rx in _DIRECT_DEVICE_PATTERNS):
        return await _deliberate_decision(
            text, request, "the request prohibits a device action rather than asking for it")
    if (arrival := _arrival_plan(text)) is not None:
        return _finalize(arrival, text, web_request=replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None))
    if (priority := _priority_read(text)) is not None:
        return _finalize(priority, text, web_request=replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None))
    if (review := _scheduled_send_review(text)) is not None:
        return _finalize(review, text, web_request=replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None))
    if (meeting := _meeting_plan(text)) is not None:
        return _finalize(meeting, mask_quoted(text), web_request=replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None))
    from service.workflows.reads import _calendar_read_args
    calendar_args = _calendar_read_args(text.strip(' *_.?!'), '', default_days=60)
    # Preserve the established generic Calendar route, including its context
    # isolation. This earlier seam handles fully consumed exclusions and the
    # exact weekend range that the older grammar cannot represent.
    if calendar_args is not None and (
            (calendar_args.get('calendar_only') is True
             and _REMINDER_SURFACE_RE.search(mask_quoted(text)))
            or '..' in calendar_args.get('period', '')):
        calendar_read = _verified_private_read([('get_upcoming',calendar_args)],
                                               'complete scoped Calendar read',text)
        return _finalize(calendar_read,text,web_request=replace(
            request,provenance=_WebProvenance.PRIVATE,current=False,query=None,
            public_reference=False,inherited=False,clarification=None))
    from service.workflows.workflow20 import personal_read
    if (read := personal_read(text)) is not None:
        private_request = replace(request, provenance=_WebProvenance.PRIVATE,
                                  current=False, query=None, public_reference=False,
                                  inherited=False, clarification=None)
        if read.direct_calls:
            decision = _verified_private_read(list(read.direct_calls),
                "complete scoped unread read", text)
        else:
            decision = _mk_scoped(list(read.tools), "personal source read", multi=len(read.sources) > 1)
            decision.required_tool_groups = read.groups
            decision.tool_argument_bindings.update(read.bindings)
            decision.forbidden_tools |= frozenset({"web_search", "web_fetch", "http_request"})
        if read.sources == ('weather',):
            decision.light_read = False
        return _finalize(decision, text, web_request=private_request)
    # Resolve local temporal possessives before the central boundary. This is
    # classification only; no shortcut may execute until completeness is known.
    if request.allowed and not request.explicit and not request.inherited and (
            _positive_local_calendar_request(text)
            or _positive_local_reminder_request(text)
            or _local_schedule_absence_query(text)):
        request = replace(request, current=False, query=None, inherited=False, clarification=None)
    if (reminder_boundary := await _reminder_compound_boundary(text, request)) is not None:
        return reminder_boundary
    clauses = _device_request_clauses(text)
    device_tools = _matched_device_tools(text)
    if len(clauses) > 1 and device_tools and not _REMINDER_CREATE_RE.search(mask_quoted(text)):
        from service.workflows.reads import _calendar_read_args
        if any(_calendar_read_args(clause, "") is not None for clause in clauses):
            decision = rule_route(text) or _mk_scoped([], "calendar and device interpretation")
            decision.tool_subset = list(dict.fromkeys(
                [*(decision.tool_subset or ()), "get_upcoming", *device_tools]))
            return _interpretation_only(_finalize(decision, text, web_request=request))
    if (draft := _standalone_authored_draft_decision(text)) is not None:
        return draft
    if _said_by_known_person(text) and (said := rule_route(text)) is not None:
        # A contact's words are private data even when a time word makes the
        # sentence look like a news lookup — see _said_by_known_person.
        return _finalize(said, text, web_request=replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None))
    if (private_read := _strict_private_read_decision(
            text, last_user=last_user, recent_users=recent_users)) is not None:
        private_request = replace(
            request, provenance=_WebProvenance.PRIVATE, current=False, query=None,
            public_reference=False, inherited=False, clarification=None,
        )
        return _finalize(private_read, text, web_request=private_request)
    if (no_web := _no_web_public_write_decision(text, request)) is not None:
        return no_web
    if _public_calendar_product_query(text):
        return _pin_web_decision(_direct_web_search(
            text.strip(), "public Calendar product query -> web_search on the agent model (router-direct)"))
    if (checklist := _checklist_route(text)) is not None:
        return _finalize(checklist, text, web_request=request)
    decision = await _route_request(
        text, web_request=request, last_user=last_user, recent_users=recent_users,
        last_assistant=last_assistant, last_tools=last_tools)
    if request.opted_out:
        # An explicit no-browse constraint can still leave a local continuation
        # (for example, save a note). Keep that constrained response on the
        # web boundary (agent model, no shell or raw HTTP) rather than letting
        # a generic fallback pick another role's model.
        decision = _pin_web_decision(decision)
    if request.allowed and request.presentations:
        decision.resolved_request += " Present the verified findings as requested: " + "; ".join(
            clause.text for clause in request.presentations) + "."
    if (request.allowed or request.private or request.opted_out or request.delivery_cancelled
            or request.acknowledgement_without_offer or request.clarification or request.standalone_offer):
        # The frozen root contract is authoritative even if an intermediate
        # fallback injects a tool into a different execution-metadata field.
        from service.tools.registry import REGISTRY
        observed = set(decision.tool_subset or ()) | set(decision.tool_argument_bindings)
        observed.update(name for name, _ in decision.direct_calls)
        observed.update(name for group in decision.required_tool_groups for name in group)
        observed.update(name for item in decision.conditional_tools for name in item[:2])
        observed.update(decision.narration_after)
        if decision.force_first_tool:
            observed.add(decision.force_first_tool)
        universe = set(REGISTRY) | observed
        forbidden = set(decision.forbidden_tools)
        if request.allowed or request.confirmed_local_request:
            authorized = set(request.authorized_tools)
            if request.confirmed_local_request:
                authorized.update(_outbound_sources(request.confirmed_local_request))
            forbidden.update(universe - authorized)
            if request.delivery is None:
                forbidden.add("lookup_contact")
        if request.standalone_offer:
            if request.delivery:
                forbidden.update(universe - (request.authorized_tools - {"web_search"}))
            else:
                forbidden.update(_CHANNEL_OUTBOUND_TOOLS | {"forward_email"})
        if request.delivery_cancelled:
            if _positive_draft_request(text):
                # "draft a reply to Priya but don't send it": the cancelled
                # delivery is the SEND, not the draft the user asked for.
                # Keep the draft tools (which never send) and the contact
                # lookup they need; every committing send stays forbidden.
                forbidden.update(_SEND_TOOLS | {"forward_email", "place_call"})
            else:
                forbidden.update(_CHANNEL_OUTBOUND_TOOLS | {"forward_email", "lookup_contact"})
        if request.private or request.opted_out:
            forbidden.update({"web_search", "web_fetch", "http_request"})
            if request.opted_out or request.inherited or request.explicit or request.current:
                forbidden.add("run_shell")
        if request.acknowledgement_without_offer or request.clarification:
            forbidden.update(universe)
            decision.needs_tools = False
        decision.forbidden_tools = frozenset(forbidden)
        decision.direct_calls = [(n, a) for n, a in decision.direct_calls if n not in forbidden]
        if decision.tool_subset is not None:
            decision.tool_subset = [n for n in decision.tool_subset if n not in forbidden]
        elif request.allowed:
            decision.tool_subset = sorted(request.authorized_tools - forbidden)
        if decision.force_first_tool in forbidden:
            decision.force_first_tool = None
        decision.conditional_tools = tuple(
            item for item in decision.conditional_tools if not forbidden.intersection(item[:2]))
        decision.narration_after -= forbidden
        decision.required_tool_groups = tuple(g - forbidden for g in decision.required_tool_groups if g - forbidden)
        decision.tool_argument_bindings = {n: a for n, a in decision.tool_argument_bindings.items() if n not in forbidden}
        if request.allowed:
            if "web_search" in decision.tool_argument_bindings:
                decision.tool_argument_bindings["web_search"] = {"query": request.query}
            # Dependent effects execute through the ordered loop, never as an
            # injected pre-search direct action. Direct source args stay frozen.
            decision.direct_calls = [] if request.authorized_effects else [
                (name, {"query": request.query}) for name, _ in decision.direct_calls if name == "web_search"]
        if request.delivery and (request.allowed or request.confirmed_local_request or request.standalone_offer):
            delivery = request.delivery
            if delivery.recipient and "lookup_contact" in (decision.tool_subset or ()):
                decision.tool_argument_bindings["lookup_contact"] = {"name": delivery.recipient}
            if literal := delivery.address or delivery.phone:
                for effect in request.authorized_effects & (_CHANNEL_OUTBOUND_TOOLS | {"schedule_send"}) & set(decision.tool_subset or ()):
                    decision.tool_argument_bindings[effect] = {"to": literal}
    return decision


_POSITIVE_DRAFT_EXTRA_RE = re.compile(
    r"(?<!not\s)(?<!n't\s)\b(?:prepare|word|write\s+up)\s+(?:\w+\s+){0,2}"
    r"(?:e-?mail|text|message|reply|response)\b|"
    r"\b(?:save|keep|leave)\s+(?:it\s+|this\s+|that\s+)?(?:as\s+)?a\s+draft\b|"
    r"\b(?:just|only)\s+(?:a\s+)?draft\b", re.I)


def _positive_draft_request(text: str) -> bool:
    """The user asks for a DRAFT (as opposed to only forbidding a send)."""
    masked = mask_quoted(text)
    return bool(_DRAFT_ONLY_RE.search(masked) or _POSITIVE_DRAFT_EXTRA_RE.search(masked)
                or _self_send_instruction(text))


def _study_reminder_no_creation(reason: str) -> RouteDecision:
    """Use the existing buffered receipt guard without enabling any action."""
    from service.tools.registry import REGISTRY
    decision = _mk("agent", reason=reason)
    decision.needs_tools = True
    decision.reminder_action = "create"
    decision.tool_subset = []
    decision.forbidden_tools = frozenset(REGISTRY)
    decision.resolved_request = (
        "No reminder has been created. This study invitation cannot authorize a write. "
        "A new complete reminder command with the user's date and time is needed. "
        "Do not call tools or claim that a reminder or study event was created.")
    return decision


def _study_reminder_confirmation(clock: str, confirmed_date: str | None) -> RouteDecision:
    """Bind a single current proposition; contradictory/stale dates cannot authorize a write."""
    from datetime import datetime
    from service.tools.timeranges import resolve_span
    from service.tools.registry import REGISTRY
    from service.tasks.compiler import compile_reminder_create

    begin, _, _ = resolve_span("tomorrow")
    target = datetime.fromtimestamp(begin)
    # Text-only history has no trusted source-turn timestamp. Assistant prose
    # cannot establish it: the reported wrong Monday becomes the *current*
    # tomorrow after midnight. Require an absolute date from this human turn.
    try:
        chosen = datetime.fromisoformat(confirmed_date) if confirmed_date else None
    except ValueError:
        chosen = None
    plan = (compile_reminder_create(
                f"remind me on {chosen:%Y-%m-%d} at {clock} to prepare for the study session")
            if chosen else None)
    if (plan is None or plan.status != "ready"
            or datetime.fromisoformat(plan.temporal.absolute_iso).date() != chosen.date()):
        # main's direct-prose path cannot verify a model's write claims. Keep
        # this turn in the existing buffered receipt guard with zero capabilities.
        # It returns a truthful no-creation receipt even if the model invents
        # success or attempts the forbidden write. A new dated command is needed.
        decision = _study_reminder_no_creation("study reminder date needs explicit confirmation")
        decision.resolved_request = (
            "No reminder has been created. The original study date cannot be verified from this history. "
            "Ask the user to state the date explicitly in a complete reminder command, for example: "
            f"'Remind me on {target:%Y-%m-%d} at {clock} to prepare for the study session.' "
            "Do not claim the reminder or study event was created.")
        return decision
    decision = _mk_scoped(["add_reminder"], "confirms one grounded study preparation reminder",
                          force="add_reminder", light=False)
    decision.reminder_action = "create"
    decision.required_tool_groups = (frozenset({"add_reminder"}),)
    decision.forbidden_tools = frozenset(REGISTRY) - {"add_reminder"}
    decision.tool_argument_bindings = {"add_reminder": {
        "title": plan.subject.value, "when_iso": plan.temporal.absolute_iso, "kind": "reminder"}}
    decision.resolved_request = (
        f"Set only the confirmed preparation reminder for {chosen:%A, %Y-%m-%d} at {clock}. "
        "Call add_reminder through the existing access-mode policy and audit path. "
        "Only its successful receipt establishes creation; no study Calendar event was requested.")
    return decision


_ASSENT_WORDS = frozenset(
    "yes yeah yep yup ya yah sure ok okay k kk sounds good great perfect cool go for it ahead do "
    "please pls thanks thank you thing alright all right fine that works absolutely definitely of "
    "course lets let's sounds-good".split())


def _assent_cannot_write_reminder(decision: RouteDecision, text: str,
                                  last_assistant: str | None) -> RouteDecision:
    """An assent that confirms an assistant's offer never writes a reminder.

    "sounds good" / "yeah go for it" after "Want me to set a reminder an hour
    before?" reached add_reminder through the previous turn's calendar tools
    (QA Z01-Z04 on PR #159), and the model wrote a reminder at a time it
    guessed. Only the user's own dated command may create one, so add_reminder
    is withheld unless THIS message names a resolvable time ("yes, remind me
    tomorrow at 9am"). A pure assent to a reminder offer becomes the
    clarify-time route, whose receipt asks for the time instead of letting the
    model claim success; "yes and also text mom" keeps its other tools.
    """
    reach = (set(decision.tool_subset or ()) | {n for n, _ in decision.direct_calls}
             | {n for g in decision.required_tool_groups for n in g})
    if "add_reminder" not in reach and not decision.reminder_action:
        return decision
    if has_alert_time(text) and resolve_alert_datetime(text) is not None:
        return decision
    words = re.findall(r"[a-z']+", text.lower())
    pure = bool(words) and all(w in _ASSENT_WORDS for w in words)
    reminder_offer = bool(last_assistant and re.search(r"\bremind", last_assistant, re.I))
    blocked = {"add_reminder", "set_timer"}
    decision.forbidden_tools = frozenset(set(decision.forbidden_tools) | blocked)
    decision.required_tool_groups = tuple(
        g for g in decision.required_tool_groups if not g & blocked)
    decision.direct_calls = [(n, a) for n, a in decision.direct_calls if n not in blocked]
    decision.tool_argument_bindings = {
        n: a for n, a in decision.tool_argument_bindings.items() if n not in blocked}
    if decision.tool_subset is not None:
        decision.tool_subset = [n for n in decision.tool_subset if n not in blocked]
    if decision.force_first_tool in blocked:
        decision.force_first_tool = None
    if reminder_offer:
        # Pure or compound ("yes and also text mom"): the reminder half takes
        # the guarded clarify-time path, whose buffered receipt replaces any
        # model claim with "I haven't created a reminder yet…". Another
        # requested action keeps its own tools and normal approval path.
        decision.reminder_action = "clarify_time"
        decision.tool_subset = list(dict.fromkeys(["get_upcoming", *(decision.tool_subset or ())]))
        decision.needs_tools = True
        if pure:
            decision.force_first_tool = "get_upcoming"
        else:
            from service.router.semantic import outbound_intent
            if outbound_intent(text):
                decision.tool_subset = list(dict.fromkeys(
                    [*decision.tool_subset, "lookup_contact", "send_message", "send_email"]))
    elif decision.reminder_action == "create":
        decision.reminder_action = ""
    return decision


def _typo_route_hint(text: str, last_tools: str | None,
                     web_request: _WebRequest) -> RouteDecision | None:
    """The route a conservatively normalized copy of `text` would take.

    Only the ROUTE is borrowed: domain, tool menu and the forced tool's name.
    Everything content-bearing that a rule derived from the normalized words —
    direct calls with arguments, argument bindings, recipients, a resolved
    request — is dropped, and the caller finalizes on the ORIGINAL text, so
    the execution contract, recipients and message bodies are re-derived from
    what the user actually typed (independent review of PR #159: a rewritten
    copy once bound send_email to "appointment@clinic.org" for
    "emial appt@clinic.org"). Returns None unless a rule produced a concrete
    tool menu for the normalized copy.
    """
    from service.router.normalize import normalize_typos

    normalized = normalize_typos(text)
    if normalized == text:
        return None
    hint = _fragment_continuation(normalized, last_tools) or rule_route(
        normalized, web_request=web_request)
    if hint is None or not hint.needs_tools or not hint.tool_subset:
        return None
    # "ping me about the appt at 3" asks for an alert; a calendar-read hint
    # would hide the reminder tool the retrieved menu still offers.
    if (re.search(r"\b(?:ping|nudge|buzz|alert|remind)\s+me\b", text, re.I)
            and "add_reminder" not in hint.tool_subset):
        return None
    hint.tool_subset = list(dict.fromkeys(
        [*hint.tool_subset, *(name for name, _ in hint.direct_calls)]))
    hint.direct_calls = []
    hint.tool_argument_bindings = {}
    hint.conditional_tools = ()
    hint.resolved_request = ""
    hint.reason += " (route detected on a typo-normalized copy; content from the original)"
    return hint


async def _route_request(text: str, *, web_request: _WebRequest,
                         last_user: str | None = None,
                         recent_users: list[str] | None = None,
                         last_assistant: str | None = None,
                         last_tools: str | None = None) -> RouteDecision:
    def finalize(decision: RouteDecision, body: str) -> RouteDecision:
        return _finalize(decision, body, web_request=web_request)

    if web_request.study_reminder_clock:
        return _study_reminder_confirmation(web_request.study_reminder_clock, web_request.study_reminder_date)
    if web_request.study_reminder_rejected:
        return _study_reminder_no_creation("study reminder invitation rejected; no replay")

    # A denial/correction is part of the unfinished list request, not a fresh
    # calendar lookup. Preserve that intent even when the current fragment only
    # says where the list should (and should not) appear.
    if (last_user and _is_harbor_todo_creation(last_user)
            and _HARBOR_SURFACE_RE.search(text) and _calendar_is_excluded(text)):
        return finalize(_harbor_todo_decision(last_user, correction=text), text)

    if web_request.acknowledgement_without_offer:
        return _mk("fast", reason="acknowledgement without a pending offer -> no replay")
    if web_request.standalone_offer:
        # With no supplied user-source history there is nothing to replay.
        # Consume only the frozen current proposition, not prior tool logs.
        offer = web_request.pending_offer
        if offer.delivery:
            delivery = offer.delivery
            effect = ("draft_message" if delivery.draft_only else "send_message") if delivery.channel == "messages" else (
                "draft_email" if delivery.draft_only else "send_email") if delivery.channel == "email" else None
            tools = ([] if delivery.address or delivery.phone else ["lookup_contact"]) + ([effect] if effect else [])
            decision = _mk_scoped(tools, "acknowledges the current standalone delivery offer", light=False,
                                  clarify_channel=effect is None)
            decision.forbidden_tools = frozenset((_CHANNEL_OUTBOUND_TOOLS | {"forward_email"}) - {effect})
            if effect and (literal := delivery.address or delivery.phone):
                decision.tool_argument_bindings[effect] = {"to": literal}
            elif delivery.recipient:
                decision.tool_argument_bindings["lookup_contact"] = {"name": delivery.recipient}
        else:
            decision = rule_route(offer.action_text, web_request=web_request)
            if decision is None or not decision.needs_tools or decision.tool_subset is None:
                # A generic action rule can request tools without selecting
                # any. Scope that result against this frozen offer too; an
                # acknowledgement must not reopen the entire registry.
                decision = _mk_scoped(await _semantic_core(offer.action_text),
                                      "acknowledges the current standalone action offer", light=False)
            # The offer's own words are the whole request, so they get the same
            # execution contract as if the user had typed them: an offered
            # reminder with no resolvable clock ("an hour before") stays on the
            # clarify-time path and can never be written from a bare "sure".
            _apply_execution_contract(decision, offer.action_text,
                                      _classify_web_request(offer.action_text))
            if decision.reminder_action or (
                    "add_reminder" in (decision.tool_subset or ())
                    and re.search(r"\bremind", last_assistant or offer.action_text, re.I)):
                # A bare assent never writes a reminder from an offer, with or
                # without history: the offer may be stale, unrelated, already
                # declined (the study-slot contracts) or relative ("an hour
                # before"), and its time is the assistant's words, not a dated
                # command from the user. It may look the event up; the loop's
                # clarify-time receipt then asks for the time instead of letting
                # the model claim a reminder was set. A typed time answer
                # continues through the existing alert-time path.
                decision.reminder_action = "clarify_time"
                decision.forbidden_tools |= {"add_reminder", "add_calendar_event", "set_timer"}
                decision.required_tool_groups = tuple(
                    g for g in decision.required_tool_groups if "add_reminder" not in g)
                decision.tool_argument_bindings.pop("add_reminder", None)
                decision.tool_subset = ["get_upcoming"]
                decision.force_first_tool = "get_upcoming"
            else:
                # Any other offer ("add that to your calendar") keeps its own
                # tools, but an assent still cannot write a reminder.
                decision.forbidden_tools |= {"add_reminder"}
                if decision.tool_subset is not None:
                    decision.tool_subset = [n for n in decision.tool_subset if n != "add_reminder"]
            decision.forbidden_tools |= _CHANNEL_OUTBOUND_TOOLS | {"forward_email"}
        decision.resolved_request = "Perform only the currently acknowledged offer: " + offer.action_text
        if offer.source_request:
            decision.resolved_request += "\nOriginal note request: " + offer.source_request
        return decision
    if web_request.confirmed_local_request:
        # The root has matched a still-pending local report proposition. Build
        # from that one frozen request, never older history or prior tool text.
        decision = _source_outbound_subset(web_request.confirmed_local_request)
        if decision is not None:
            return decision
        return _mk("fast", reason="confirmed local report has no complete source contract")
    if web_request.clarification:
        decision = _mk("agent", reason="public follow-up is ambiguous -> clarify without tools")
        decision.resolved_request = web_request.clarification
        decision.forbidden_tools = frozenset({"web_search", "web_fetch", "http_request", "run_shell"})
        return _pin_web_decision(decision)
    # A topic substitution keeps the preceding operation. "And in biotech?"
    # after news asks for news, even if the new topic has its own data tool.
    web_opt_out = web_request.opted_out
    live_web_lookup = web_request.allowed
    live_lookup_write = web_request.write_intent

    # A reminder title is authored data, not a command to Harbor.  Resolve the
    # typed reminder before applying a coincidentally matching web opt-out in
    # titles such as "never use the oven" or "don't use the oven".
    if (web_opt_out and not live_lookup_write
            and _REMINDER_CREATE_RE.search(text)):
        reminder = rule_route(text, web_request=web_request)
        if reminder is not None and "add_reminder" in (reminder.tool_subset or ()):
            return finalize(reminder, text)

    if live_web_lookup and web_request.continuations:
        action_clauses = [(c.start, c.text) for c in web_request.continuations if not c.negated]
        if web_request.delivery:
            action_clauses.append((web_request.delivery.start, web_request.delivery.text))
        actions = tuple(action for _, action in sorted(action_clauses))
        if actions:
            decision = await _compound_route(text, clauses=(web_request.source, *actions), web_request=web_request)
            if decision is None:
                decision = _mk("agent", reason="unresolved mixed public/local request -> clarify without tools")
                decision.resolved_request = "Please clarify the separate action to perform after the public lookup."
                decision.forbidden_tools = frozenset({"web_search", "web_fetch", "http_request", "run_shell"})
                return _pin_web_decision(decision)
            _bind_public_web_source(decision, web_request)
            # The public source precedes any action depending on its result.
            decision.required_tool_groups = tuple(dict.fromkeys((frozenset({"web_search"}), *(
                group for group in decision.required_tool_groups if group != frozenset({"web_search"})))))
            if web_request.delivery:
                outbound = _public_delivery_decision(web_request)
                decision.tool_argument_bindings.update(outbound.tool_argument_bindings)
                decision.forbidden_tools |= outbound.forbidden_tools
            return decision
        # A prohibited delivery is a constraint, never part of a public query.
        decision = _direct_web_search(web_request.query, "public search with local-action constraints")
        decision.forbidden_tools |= frozenset(_ALL_MUTATING_TOOLS)
        return _pin_web_decision(decision)
    if live_web_lookup and web_request.delivery:
        return _public_delivery_decision(web_request)
    if web_opt_out and not live_lookup_write:
        decision = _mk(
            "agent",
            reason="live-information wording with explicit no-web request -> answer without tools",
        )
        decision.forbidden_tools = frozenset({"web_search", "web_fetch", "http_request", "run_shell"})
        return _pin_web_decision(decision)
    if live_web_lookup and not live_lookup_write:
        query = web_request.query
        decision = _direct_web_search(
            query, "current public information -> web_search on the agent model (router-direct)")
        return _pin_web_decision(decision)
    # Resolve this before the outbound workflow: its conversational “send me”
    # means display the summary in Harbor, not deliver it through another app.
    if (args := _dated_messages_summary_args(text)) is not None:
        return finalize(_mk_direct([("summarize_messages", args)],
            "dated Messages summary -> summarize_messages (router-direct)"), text)
    if (args := _inline_email_summary_args(text)) is not None:
        return finalize(_mk_direct(
            [("summarize_emails", args)],
            "email summary requested in Harbor -> summarize_emails (router-direct)"), text)
    # Time answers continue the authorized reminder request, not a new generic
    # calendar read. A missing-item complaint first checks real reminders;
    # it must not repeat the previous memory-save substitution.
    if last_assistant and asks_alert_time(last_assistant):
        if is_unsupported_time_answer(text):
            d = _mk_scoped(["get_upcoming"], "reminder clock needs clarification",
                           expect=False, light=False)
            d.reminder_action = "clarify_time"
            return finalize(d, text)
        if is_time_answer(text):
            d = _mk_scoped(["get_upcoming", "add_reminder"],
                           "reminder alert-time answer", light=False, multi=True)
            d.reminder_action = "create"
            return finalize(d, text)
        # The user may correct ownership or say which reminder app they mean
        # without answering the still-missing lead time. Keep the unfinished
        # reminder intent instead of routing the word “reminders” as a fresh
        # calendar read and leaking the raw schedule when narration is empty.
        if (last_user and _REMINDER_CREATE_RE.search(last_user)
                and re.search(r"\b(?:reminders?|for\s+me|myself|i\s+need\s+it|"
                              r"do\s+it)\b", text, re.I)):
            d = _mk_scoped(["get_upcoming"],
                           "reminder clarification still awaiting alert time",
                           expect=False, light=False)
            d.reminder_action = "clarify_time"
            return finalize(d, text)
    # Cross-tool reports need an execution plan, not a bag of related schemas.
    # Check this before generic confirmations and compound decomposition so a
    # bare "yes" can recover the prior recipient/channel and so the send step
    # cannot be replaced by a neighboring calendar or mail-management action.
    if (outbound := _source_outbound_subset(
            text, last_user=last_user, recent_users=recent_users,
            last_assistant=last_assistant,
            last_tools=last_tools, web_request=web_request)) is not None:
        if not outbound.needs_tools:
            # An explicit source conflict is a frozen clarification, not an
            # incomplete contract for finalization to fill with read tools.
            return outbound
        decision = finalize(outbound, text)
        if "web_search" in decision.tool_argument_bindings:
            return _pin_web_decision(decision)
        return decision
    if (offered_text := _offered_text_confirmation(text, last_assistant)) is not None:
        return finalize(offered_text, text)
    if (last_assistant and re.fullmatch(
            r"\s*(?:i\s+)?(?:don'?t|do not|can'?t|cannot)\s+(?:see|find)\s+(?:it|the reminder)[.!?]*\s*",
            text, re.I) and re.search(r"\breminder\b", last_assistant, re.I)):
        prior = {n.strip() for n in (last_tools or "").split(",")}
        if prior & {"get_upcoming", "remember", "add_reminder", "update_reminder"}:
            d = _mk_scoped(["get_upcoming"], "verify missing reminder, not calendar event",
                           light=False, force="get_upcoming")
            if not (prior & {"add_reminder", "update_reminder"}):
                d.reminder_action = "clarify_time"
            return finalize(d, text)
    # Checked before EVERYTHING else, including rule_route: a bare "yes"/"go
    # ahead" would otherwise match TRIVIAL_RE and get sent to the tool-less
    # fast model, even though it's confirming an action the assistant just
    # offered. This is the fix for having to be unnaturally literal with follow-ups.
    if confirms_offered_action(text, last_assistant):
        # "yes" / "go ahead" — the tools to offer are whatever the PREVIOUS turn
        # was working with, not the entire registry.
        #
        # Verified failure 2026-08-09: "yes archive them", right after Harbor had
        # listed emails, was handed all 55 tools — the configuration this
        # project measured as WORST at tool selection (5-7 tools -> 3/3 correct
        # calls, all 44 -> 2/3). It called view_emails again and never
        # archive_email. That is the exact moment accuracy matters most: the
        # user has already said do it.
        #
        # `last_tools` is the previous assistant turn's tool_digest, so a
        # confirmation inherits that turn's domain — reusing the same mapping
        # _fragment_continuation uses, plus the domain's WRITE tools, because a
        # confirmation is nearly always approving an action rather than another
        # read. Falls back to the full toolset when the previous turn used no
        # tools, which is the case this can't infer anything about.
        if (inherited := _confirmation_subset(last_tools)) is not None:
            return _assent_cannot_write_reminder(finalize(inherited, text), text, last_assistant)
        # No inheritable domain (the previous turn used no tools). Retrieve on
        # the ASSISTANT's last message rather than on the user's "yes" — "yes"
        # carries no signal at all, while the offer being confirmed describes
        # the action in full. Falling back to the whole registry here is the
        # documented worst case: "yes archive them" was handed all 55 schemas
        # and called view_emails instead of archive_email, at the exact moment
        # the user had already said do it.
        d = _mk("agent", tools=True, reason="confirms an action the assistant just offered")
        d.tool_subset = await _semantic_core(
            last_assistant or text, context_open=_continues_effect_turn(last_user, last_tools, text))
        d.multi_round = True
        return _assent_cannot_write_reminder(finalize(d, text), text, last_assistant)
    # A bare scope fragment ("from yesterday") continuing the previous
    # light-read turn -> stay on that same the summarizer domain instead of falling to
    # the the agent model default. Checked before rule_route since the fragment names
    # no domain of its own and rule_route would find nothing to match.
    # Answering Harbor's own "text or email?" — checked BEFORE rule_route, which
    # would otherwise read a bare "email" as an inbox lookup and hand back a
    # read-only subset, leaving Harbor unable to act on the answer to the question
    # it had just asked. See _channel_answer_subset.
    if (chan := _channel_answer_subset(text, last_assistant, last_tools)) is not None:
        return finalize(chan, text)
    if (reply := _contextual_reply_subset(text, last_tools)) is not None:
        return finalize(reply, text)
    if (notify := _notify_correction_subset(text, last_tools)) is not None:
        return finalize(notify, text)
    if (correction := _reminder_correction_subset(text, last_tools)) is not None:
        return finalize(correction, text)
    if (repair := _reminder_repair_subset(text, last_assistant, last_tools)) is not None:
        return finalize(repair, text)
    if (edit := _edit_reference_subset(text, last_assistant, last_tools, last_user)) is not None:
        return finalize(edit, text)
    if (cont := _fragment_continuation(text, last_tools)) is not None:
        return finalize(cont, text)
    # Quoted or hypothetical text can contain highly actionable words while
    # explicitly asking only for an explanation. These recurring shapes must
    # not be decomposed into machine actions from the quoted content.
    if (re.match(r"\s*(?:explain\s+(?:this\s+error\s+message|why\s+a\s+variable|"
                 r"the\s+musical\s+notes)|if\s+i\s+said\b|"
                 r"summari[sz]e\s+only\s+this\s+supplied\s+email)", text, re.I)
            and re.search(r"\b(?:do\s+not|don'?t)\b", text, re.I)):
        return finalize(_mk("fast", reason="quoted/hypothetical explanation only"), text)
    if (compound := await _compound_route(text, web_request=web_request)) is not None:
        return compound
    decision = rule_route(text, web_request=web_request)
    if decision is not None and decision.needs_tools and decision.tool_subset is None:
        retrieved = await _semantic_core(
            text, context_open=_continues_effect_turn(last_user, last_tools, text))
        decision.tool_subset = retrieved
        decision.reason += f" -> retrieved tools ({len(retrieved)})"
        # Default: heterogeneous by construction — the rule established that a
        # tool is wanted but not which domain, so these are not alternatives
        # the way one domain's read/summarize pair is. Same reasoning as the
        # ambiguous fallback below sets it.
        #
        # EXCEPTION: a domain rule that already knows its own tools ARE
        # alternatives (_mk_scoped's `multi` param, carried through as
        # multi_round_on_retrieval) — e.g. apps/media or device control, where
        # "open safari" is done after one open_app call. Forcing multi_round
        # True there would be a real regression: it disables the
        # narration-thinking-skip for a route that never needed several tools
        # in the first place, undoing a measured win (see narration_after's
        # docstring) for no reason tied to retrieval at all.
        decision.multi_round = (decision.multi_round_on_retrieval
                                if decision.multi_round_on_retrieval is not None
                                else True)
    if decision is None:
        # Typos and chat shorthand ("whats on my calender tmrw", "txt alex
        # ok") defeated every keyword rule above and fell to the generic
        # retrieved menu. The same rules get one more look at a normalized
        # copy — as a ROUTE-DETECTION hint only. See _typo_route_hint.
        if (hint := _typo_route_hint(text, last_tools, web_request)) is not None:
            return finalize(hint, text)
        # Before falling back to the generic core set: does this CONTINUE the
        # write the previous turn just made? "set some more the day before it"
        # names no domain and matches no rule, so it landed on the core tools —
        # which contain no add_reminder — and the model answered "I don't have
        # the ability to create new calendar events or reminders with my
        # available tools." It does; it just wasn't handed them. Inheriting the
        # previous turn's domain is the same trick _confirmation_subset uses for
        # a bare "yes". See _WRITE_CONTINUATION_RE.
        if (wcont := _write_continuation_subset(text, last_tools)) is not None:
            return finalize(wcont, text)
        # The user's own named item ("what's my Amazon order"): nothing above
        # recognised the request, so before it reaches the generic fallback
        # (which left Notes to the model's pick) search Notes first and
        # conversation history second. Fall-through only — see
        # _named_topic_lookup.
        if _named_topic_lookup(text):
            return finalize(_mk_scoped(
                ["search_notes", "recall"],
                "named-topic lookup -> search_notes then recall (fall-through)",
                force="search_notes"), text)
        # No separate LLM-classify step for local requests anymore (previously
        # the summarizer, or the agent model itself when resident, or the Air). It was a real,
        # measured reliability problem: a live 20-prompt test found ~15% of
        # genuinely tool-needing requests got silently mis-classified as
        # needs_tools=False by that extra step — before the agent model ever got a
        # chance to see the request, so no amount of tool-calling hardening in
        # the agent loop could save it. On top of that it cost either an Air
        # round-trip or a small-model swap, for a latency difference the user
        # found negligible. Ambiguous prompts now go straight to the agent model via
        # the agent loop with tools AVAILABLE — tool_choice stays "auto"
        # (expect_tool_first=False), so the agent model decides for itself rather than
        # being forced, which avoids the opposite failure mode (forcing a tool
        # call on a genuinely conversational prompt and getting a refusal
        # instead of an answer — see expect_tool_first's docstring).
        #
        # It no longer offers the WHOLE registry, though. That was 55 schemas
        # (~9,600 tokens) plus the unscoped system prompt (~4,800) — 14,400
        # tokens of fixed overhead before the user's message, on the route that
        # also measures worst at picking a tool (5-7 offered -> 3/3 correct
        # calls, all 44 -> 2/3, and it reached for an unrelated tool). It now
        # gets _CORE_TOOLS: the user's own data, their memory, and run_shell as
        # an escape hatch. See _CORE_TOOLS for why that covers this route's real
        # traffic.
        #
        # Built with _mk rather than _mk_scoped on purpose — _mk_scoped defaults
        # expect_tool_first=True, and forcing a tool call here is exactly the
        # failure this route exists to avoid ("any new ideas for the project"
        # getting refused because nothing sensible was callable).
        # RETRIEVED, not static, since 2026-08-18. `_CORE_TOOLS` is a fixed list
        # of 14 hand-picked names, which was the right answer while the registry
        # held ~54 tools and every prompt landing here was a conversational
        # follow-up. It does not survive the registry growing: a static core
        # cannot contain a timer tool, a file-search tool and a transit tool at
        # once without becoming the 44-tool menu this route was scoped to escape.
        #
        # So the fallback now EMBEDS the request and offers the ~10 best-matching
        # tools out of the whole registry (see router/semantic.py). The menu the
        # model sees stays the same size no matter how large the registry gets —
        # which is the only number that affects either the context budget or
        # selection accuracy.
        #
        # The static list stays as the safety net, deliberately: if the embedder
        # is unreachable (oMLX down, model not installed, request timed out)
        # this route must still work. Offering the previous 14 tools is a
        # degraded fallback; offering nothing is a broken turn.
        core = await _semantic_core(
            text, context_open=_continues_effect_turn(last_user, last_tools, text))
        decision = _mk("agent", tools=True, expect_tool_first=False, source="default",
                       reason=f"ambiguous -> retrieved tools ({len(core)}), model decides")
        decision.tool_subset = core
        # multi_round=True: the core set is heterogeneous (calendar, notes,
        # mail, messages, memory, run_shell, …) — its tools are NOT alternatives
        # the way a single domain's read/summarize pair is, so the broad
        # narration mode's "stop thinking once anything answered" premise does
        # not hold here. See RouteDecision.multi_round.
        decision.multi_round = True
    return finalize(decision, text)

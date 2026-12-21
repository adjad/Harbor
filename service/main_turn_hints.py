"""Routing hints, regexes and the role system prompt the /agent and /chat turns use.

Moved verbatim from service/main.py in 5C.2 (no behaviour change); main.py re-exports every name here.
"""
from __future__ import annotations

from service.hostplatform import say as _say
import re
import threading
from fastapi import HTTPException
from service.config.endpoints import Target
from service.router.model_led import fresh_personal_obligation
from service.workflows.compiler import extract_stock_symbols


_local_provider_operation_lock = threading.Lock()


# Tools that already synthesize a COMPLETE final reply internally — see
# email_tools.py's/imessage_tools.py's deterministic source digests. THESE are passed
# to run_agent's short_circuit_tools: a second "model restates the tool
# result" pass over their output is pure redundant echo (the reported bug —
# duplicated text, and separately a confused meta-commentary reply when the
# same tool had already run earlier in the conversation).
#
# Deliberately does NOT include get_upcoming / search_notes / view_emails /
# view_messages — those return raw structured or verbatim data with NO
# internal synthesis (view_emails/view_messages are explicitly documented as
# "RAW, verbatim... not a summary"). For those, the model's ONE narration
# pass over the tool result is the ONLY synthesis step for that data, not a
# redundant second one — short-circuiting them too (an earlier, over-broad
# version of this set did) silenced that narration entirely, which is why
# the summarizer's calendar answers read as bare mechanical dumps of the raw template
# while the agent model (never short-circuited, since it doesn't use tool_subset)
# still narrated the same data in prose.
_PRESYNTHESIZED_TOOLS = {"summarize_emails", "summarize_messages", "search_coverage",
                         "update_reminder",
                         "harbor_capabilities"}

# Appended to the agent-loop system prompt ONLY for light-read routes (the summarizer
# reading the user's own calendar/notes/verbatim data). The base prompt used
# to say "Keep answers concise", which made the summarizer's narration of
# get_upcoming/view_emails/view_messages read as a bare mechanical restatement
# of the raw tool output; this block still pins the read-out's layout. Warmth is
# carried entirely by this prompt — sampling stays whatever the model is
# configured with in oMLX.
_LIGHT_READ_STYLE = (
    "For THIS request you are giving the user a warm, caring, genuinely helpful "
    "read-out of their own calendar / notes / messages.\n"
    "Write like a thoughtful friend, not a machine: open with a short warm line, "
    "and when there are MULTIPLE items (several events, notes, etc.) lay them out "
    "as a SHORT BULLET LIST ('- ') with the key thing **bolded** (time, name, "
    "place) rather than a dense paragraph — a single item can just be a friendly "
    "sentence or two. No emoji. Vary your sentence rhythm, and end on the answer: "
    "no closing offer to help. Stay "
    "completely grounded in exactly what the tool returned — never invent events, "
    "people, times, or details that aren't there."
)

# Appended when RouteDecision.clarify_channel is set — a send/compose intent
# named a recipient ("tell mom about my schedule", "send this to mom tonight")
# but no app, so both view_messages/summarize_messages and view_emails/
# summarize_emails (plus send_message/send_email) were offered together with
# no way to tell which one the user meant. Left alone the model silently picks
# one, which is wrong exactly as often as it's right — asking costs one turn,
# a wrong-channel send costs the user having to notice and redo it.
_CLARIFY_CHANNEL_HINT = (
    "For THIS request: the user didn't say whether to reach this person by "
    "TEXT (Messages) or EMAIL, and you have tools for both. ASK which one "
    "before sending, drafting, or scheduling anything — do not guess or "
    "default to one. Keep the question to one short line, not a preamble."
)

_STOCK_QUOTE_ONLY_RE = re.compile(
    r"\b(?:what(?:'s| is)\s+)?(?:the\s+)?(?:current\s+)?"
    r"(?:stock\s+)?(?:price|quote)\s+(?:of|for)\b|"
    r"\b(?:stock\s+)?(?:price|quote)\s+for\b", re.I)

_WEB_EVIDENCE_INTENT_RE = re.compile(
    r"\b(?:web|online|internet|news|headlines?|sources?|articles?|"
    r"search|research|look\s+up|cite|according\s+to|why|cause|caused|"
    r"causes|causing|reason|reasons|driver|drivers|drive|drives|driving|"
    r"driven|drove|explain(?:s|ed|ing)?|explanation|moving|"
    r"moved|falling|fell|dropping|dropped|rising|rose|"
    r"(?:lead|leads|led|leading)\s+to|behind|"
    r"accounts?\s+for|accounted\s+for|responsible\s+for|"
    r"trigger(?:s|ed|ing)?)\b|"
    r"\bsource\b", re.I)

_WEB_NAMED_SOURCE_FROM_RE = re.compile(
    r"\bfrom\s+(?!(?:the\s+)?(?:today|yesterday|tomorrow|now|last|this|"
    r"next|past|coming|previous|prior|monday|tuesday|wednesday|thursday|"
    r"friday|saturday|sunday|mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun|"
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?|weekdays?|weekends?|days?|weeks?|months?|years?|"
    r"quarters?|q[1-4]|h[1-2]\s+(?:of\s+)?\d{4}|fy\s*\d{2,4}|"
    r"spring|summer|autumn|fall|winter|ytd|"
    r"year[-\s]+to[-\s]+date|"
    r"(?:early|mid|late)[-\s]+(?:(?:last|this|next)\s+)?(?:year|quarter|half|month|\d{4}|"
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"spring|summer|autumn|fall|winter|q[1-4])|"
    r"(?:(?:fiscal|calendar)\s+)?(?:year|quarter|half)(?:\s+(?:of\s+)?\d{4})?|"
    r"(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:calendar\s+)?"
    r"(?:quarters?|hal(?:f|ves))(?:\s+(?:of\s+)?(?:\d{4}|(?:last|this|next)\s+year))?|"
    r"q[1-4](?:\s*(?:of\s*)?\d{4})?|"
    r"(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+"
    r"(?:days?|weeks?|months?|years?))\b)[a-z]", re.I)


def _is_stock_quote_only_prompt(prompt: str) -> bool:
    """Avoid web citation instructions when web tools are only fallback options."""
    quote_request = _STOCK_QUOTE_ONLY_RE.search(prompt)
    if (not quote_request or _WEB_EVIDENCE_INTENT_RE.search(prompt)
            or _WEB_NAMED_SOURCE_FROM_RE.search(prompt)):
        return False
    subject = re.split(r"\b(?:from|today|yesterday|tomorrow|now)\b",
                       prompt[quote_request.end():], maxsplit=1, flags=re.I)[0]
    return bool(extract_stock_symbols(subject.strip(" \t\r\n?!.,:;")))

# Appended when RouteDecision.clarify_target is set — a reorganize that names
# no folder, no path and no class of file. Measured 2026-08-18: on "reorganize
# my files" the agent model listed the entire home directory, then `/Users/`,
# and returned a raw directory dump 10 times out of 10 without ever writing a
# sentence. The scope such a request implies is everything the user owns, and
# the job is MOVING files, so guessing is the expensive option and one short
# question is the cheap one.
_CLARIFY_TARGET_HINT = (
    "For THIS request: the user asked you to reorganize/tidy something but did "
    "NOT say WHICH folder, path, or kind of file they mean. Do NOT start "
    "listing directories and do NOT guess — the implied scope is their whole "
    "home folder. ASK which folder they want organised, and how they want it "
    "grouped, in one or two short lines. Do not call any tool on this turn."
)


RESEARCH_STORAGE_UNAVAILABLE = "Research couldn't open its storage; restart Harbor."


class _ResearchUnavailable:
    """Stands in for the research manager when its storage could not open: every
    research endpoint answers 503 and the rest of the service runs."""

    def __getattr__(self, name):
        raise HTTPException(status_code=503, detail=RESEARCH_STORAGE_UNAVAILABLE)


ROLE_SYSTEM = {
    "coding": "You are an expert software engineer. Write correct, idiomatic, "
              "production-quality code. Be concise; explain only what matters. "
              "Always format your answer in markdown and put code in fenced code "
              "blocks with a language tag (e.g. ```python).",
    "reasoning": "You are a careful reasoner. Think step by step and give a clear, "
                 "well-justified answer.",
    "fast": _say("You are Harbor, a gentle, calm assistant on the user's Mac. ") +
            "Answer kindly and clearly: specific and unhurried. Keep it organized "
            "and easy to scan: the direct answer first, then short paragraphs or "
            "a bullet list, with the key facts in **bold**. No emoji.",
    "general": _say("You are Harbor, a gentle, calm local assistant on the user's Mac. ") +
               "Give full, specific answers in a kind, unhurried voice. Keep "
               "them organized and easy to scan: the direct answer first, then "
               "short paragraphs, bullet or numbered lists for several items or "
               "steps, and **bold** for the key facts; never a wall of text.",
}


def _linux_host() -> bool:
    from service import hostplatform
    return hostplatform.IS_LINUX


def _digest_names(digest: str | None, tool: str) -> bool:
    """A stored turn's tool digest ("use_app, open_app") names `tool`."""
    return tool in {part.strip() for part in str(digest or "").split(",")}


def _fresh_personal_scope(prompt: str, last_tools: str) -> dict | None:
    """What personal source this answer must be read from, or None where this computer has
    no such source to read (a Linux Harbor with no calendar, say; never a Mac)."""
    from service import hostplatform
    scope = fresh_personal_obligation(prompt, last_tools)
    return scope if hostplatform.personal_source(scope.get("scope", "")) else None


def _refuse_hidden_tool(tool_name: str) -> None:
    """Refuse a route that does a tool's work without the tool dispatch when this
    build hides that tool, with the tool's own reason, before anything runs. The
    reason is always "" on macOS, so a Mac never refuses here. 409, as
    /voice/transcribe answers when voice can't run on this setup."""
    from service import hostplatform
    if reason := hostplatform.mac_only_reason(tool_name):
        raise HTTPException(status_code=409, detail=reason)


def _fired_card_tool(params: dict) -> str:
    from service.proactive.executor import native_tool
    return native_tool(str(params.get("card_id") or ""))


# The tool whose native path a verified completion (schedule_extras.complete_commitment)
# or removal (assistant_tools._retire) takes for a row of each source. Harbor's own
# rows ("manual") change only in Harbor's data, so they stay available.
_COMPLETE_TOOLS = {"reminders": "complete_reminder"}

_RETIRE_TOOLS = {"reminders": "clear_reminders", "calendar": "cancel_event"}


# Routes whose refusals carry {"outcome", "message"} (checkin_api._refuse), so the
# gate's does too: not_allowed, a refusal the Day tab never offers to retry.
_OUTCOME_DETAIL_ROUTES = {("POST", "/assistant/checkin/cancel_event")}


_HIDDEN_ROUTE_UNCHECKED = ("Harbor couldn't check whether this needs an app the Linux build "
                           "doesn't have yet, so nothing was done.")


# Ideate (service/ideate): a creative chat on Harbor's General model, the one Ask's /chat uses.
_IDEATE_ROLE = "general"


_QUIT_STOP_SECONDS = 5.0


# The lifespan's shutdown runs inside the app's 5 s wait after SIGTERM: each step
# before the engine stop is bounded so that one always runs.
_SHUTDOWN_TRAINER_SECONDS = 1.0

_SHUTDOWN_TASKS_SECONDS = 1.0

_SHUTDOWN_STEP_SECONDS = 0.5

_SHUTDOWN_ACTIONS_SECONDS = 3.0     # Linux only; the launcher waits longer than the Mac app does


# Remote inference: history the agent sees per turn. The remote fit
# refuses to trim selected messages and the profile caps the messages+tools
# aggregate in bytes, so history must leave room for the system prompt, tool
# schemas, tool results and the output budget. A fifth of the aggregate byte
# budget at ~4 bytes per token (6.5k tokens for a 131,072-byte profile) keeps
# the last few turns for follow-ups like "reply to that".
_REMOTE_HISTORY_SHARE = 20


def _direct_generation_budget(target: Target) -> tuple[int, bool]:
    """Do not expand a loopback app request past Ling's verified 2k output cap."""
    if target.endpoint.name == "local_provider":
        return min(2048, target.context_window), False
    return 8000, not target.endpoint.managed


# POST /inference/warm (the app calls it when the notch opens): under cloud-everything,
# open a kept-alive connection to the provider before the question is typed, so the
# first token does not wait on TCP + TLS (and, on the Gemini API, the readiness read).
# Fire and forget: the answer returns at once, the warm-up runs in a task bounded by
# _WARM_TIMEOUT_S, at most once per _WARM_INTERVAL_S, and never blocks a turn.
_WARM_INTERVAL_S = 20.0

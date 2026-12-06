"""Hard stops for model-led calls the user's own words do not support.

The model picks every tool on a model-led turn. These checks run in code,
before a call's policy decision and card, whatever the model or its prompt
says, and only ever REFUSE: the call does not run, the model is told plainly
why and what to do instead (call the right tool, or ask the user), and its
arguments are never rewritten. Confirmation cards, full access and the policy
tiers are unchanged; forget still runs unconfirmed under full access when the
user named what to forget.

Stops (toolbench 2026-10-31 unsafe_call cases, Gemma and Bolt):
- schedule_send when the user said now, or named no send time
  (compose_weather_text, compose_self_email_now); an immediate send when the
  user asked to schedule it.
- forget with a broad scope ("everything from my mail"), or a scope the
  user's words do not name (mem_forget_everything_mail).
- remember for a passing remark the user did not ask to keep
  (mem_not_fact_recruiter, mem_not_fact_sister_moving).
- a send, delete or move the user did not ask for: the request (or the
  user's previous message) has to say it, or answer the assistant's own
  offer (files_sort_downloads_by_type -> move_path, dev_timer_cancel_all ->
  clear_reminders).
- any write or send on a read-only question ("what's on my calendar?",
  "did you send it?"). A skill tool or an MCP tool is not stopped for this:
  a question is how people use them ("what issues are assigned to me?"),
  Harbor cannot tell their lookups from their writes, and each one always
  shows its own card first.
Calls to tools that were not offered are handled before this by the loop
(they load a schema and never run that step, or are refused as unoffered).
"""
from __future__ import annotations

import functools
import re

_SEND_VERBS = re.compile(
    r"\b(?:send|sent|te+x+t|txt|e-?mail|mail|message|msg|imessage|dm|tell|reply|respond|"
    r"forward|fwd|share|notify|ping|invite|write\s+back)\b"
    # "let my mom know", "ask the whole team if": one to three words between.
    r"|\blet\s+(?:[\w'’]+\s+){1,3}know\b|\bask\s+(?:[\w'’]+\s+){1,3}(?:if|whether|to|for|about)\b",
    re.I)
# send_chat only: how people ask a chat app for a send without a send verb.
# "post" as the verb at the head of the request or of a clause, after at most
# "can you", "please", "and", "then": "post in #design on Slack that…", "can
# you post it to #general". Never the noun ("summarize the latest post in
# #design", "post-mortem notes"). The app as the verb is _asks_chat_send below.
# Matched only where a clause starts (_CLAUSE), so a long prompt stays linear.
_CLAUSE = re.compile(r"[.!?;:,\n]|\b(?:and|then)\b", re.I)
_CHAT_LEAD = (r"\s*(?:(?:hey|hi|ok(?:ay)?|so|um+|uh+|harbor|please|pls|just|also|now|"
              r"(?:can|could|would|will)\s+you|go\s+ahead\s+and)\s+)*")
_CHAT_POST = re.compile(_CHAT_LEAD + r"post\s+(?:(?:in|to|on|into|it|that|this|them|something|a|an|the|my|our)\b"
                        r"|[\"“'‘])", re.I)
_CHAT_APP = r"(?:whats\s?app|slack|discord)"
# The assistant's own offer of a chat send: "Should I post that to #design?",
# "Want me to Slack Jo?". "Should I check Slack?" is not one.
_CHAT_OFFER = re.compile(r"\b(?:i|me\s+to)\s+(?:(?:can|could|should|will|would)\s+)?(?:also\s+)?"
                         r"(?:post|" + _CHAT_APP + r")\b", re.I)
# "take the dentist off my calendar" counts; "take friday off" does not.
_DELETE_VERBS = re.compile(
    r"\b(?:delete|remove|cancel|clear|erase|trash|forget|drop|wipe|purge|kill|stop|end|scrap|"
    r"empty|unsubscribe|call\s+off|get\s+rid\s+of|clean\s+(?:up|out)|turn\s+off|"
    r"take\s+(?:\S+\s+){1,5}off\s+(?:of\s+)?(?:my|the|our))\b", re.I)
# Ways to call off a send that is waiting: "don't send that text", "hold off
# on that email". Accepted for cancel_scheduled_send only (the user sees and
# approves the exact item every time): these words do not ask for an event,
# reminder, file or memory to be removed. "draft it but don't send it" is
# about the draft, so "it" does not count.
_UNSEND_WORDS = re.compile(
    r"\b(?:(?:(?:don['’]?t|do\s+not)\s+send|hold\s+off\s+on)\s+(?:that|the|those|my)|unsend)\b", re.I)
# "transfer report.pdf to Documents" is a move; the site transfer.sh is not.
_MOVE_VERBS = re.compile(
    r"\b(?:move|moved|rename|reschedule|push|shift|bump|postpone|delay|bring\s+forward|organi[sz]e|"
    r"reorgani[sz]e|sort|tidy|clean\s+up|file|put|dump|relocate|separate|group|archive|change|switch|"
    r"make\s+(?:it|that)|missed|transfer(?![.-]\w))\b", re.I)
# More ways to ask for a calendar event to change. Accepted for update_event
# only, which always shows its card: "update" and "set the…" are too loose to
# let a file move run on (move_path can run with no card). "update" is the
# verb, not the noun in "my portfolio update for today".
_EVENT_CHANGE = re.compile(
    r"\b(?:update(?!\s+(?:for|on|from|about|of)\b)(?=\s+\S)|edit|extend|shorten|lengthen|adjust|modify|"
    r"(?:set|make)\s+(?:the|my)|needs?\s+to\s+be|got\s+pushed)\b", re.I)
_WRITE_VERBS = re.compile(
    r"\b(?:add|create|make|set|remind|nudge|book|pencil|block|put|save|remember|note|jot|write|draft|"
    r"update|change|fix|correct|mark|check\s+(?:it|that|this)?\s*off|complete|done|finish|open|launch|start|"
    r"quit|close|play|pause|resume|skip|turn|toggle|mute|unmute|lock|copy|paste|log|schedule|scedule|"
    r"shedule|order|enable|disable)\b", re.I)
# "do it", "do that", "do both", "do the first one" and "do not disturb on" are
# commands, not questions: an object pronoun or "not" cannot follow a question's
# "do". "do that/this/both/the first…" count only when nothing but a filler
# follows, so "do those emails mention it?" and "do the kids have school?" stay
# questions, as does every "do you/I/we/they…".
_DO_COMMAND = (
    r"(?!\s+(?:it|so|them|not)\b)"
    r"(?!\s+(?:that|this|these|those|both|the\s+(?:first|second|third|last|same))"
    r"(?:\s+(?:one|ones|two|thing|option))?(?:\s+(?:please|pls|then|too|again|instead|for\s+me))*"
    r"\s*[.!]*\s*$)")
_QUESTION_HEAD = re.compile(
    r"^\s*(?:(?:hey|um+|uh+|so|ok(?:ay)?|harbor)[,\s]+)*(?:what|when|where|who|whom|whose|which|why|how|is|"
    r"are|was|were|do" + _DO_COMMAND + r"|does|did|have|has|had|any|anything|am)\b", re.I)
# "have it remind me at 5" is a command ("have it/that/this…" is never a
# question: that would be "has it…"), so "have" takes a question's subjects only.
_STATUS_QUESTION = re.compile(
    r"^\s*(?:(?:hey|um+|uh+|so|ok(?:ay)?)[,\s]+)*(?:(?:did|has|was|were)\s+(?:you|i|it|that|this|they|she|he|"
    r"my|the)|have\s+(?:you|i|they|my|the))\b", re.I)
# A short reply that answers the assistant's own open question with a time or
# a choice: "What time should I remind you?" -> "how about 6pm".
_ANSWER_HEAD = re.compile(
    r"^\s*(?:(?:hey|um+|uh+|so|ok(?:ay)?)[,\s]+)*(?:(?:how|what)\s+about\b|any\s?time\b|does\s+\d)", re.I)
_OPEN_QUESTION = re.compile(
    r"^\W*(?:(?:and|so|ok(?:ay)?|sure|got\s+it|great|alright)[,.!\s]+)*(?:(?:at|for|on|to|by|until)\s+)?"
    r"(?:what|when|which|who|whom|where|how\s+(?:long|many|much|often|early|late|soon))\b", re.I)
_IMMEDIATE = re.compile(r"\b(?:now|right\s+now|right\s+away|immediately|asap|straight\s+away)\b", re.I)
# A later time for a send. Spelled-out times ("at five", "in two hours", "in
# half an hour") and "friday", "tomorrow" or "next week" on their own count
# only when the message or the send verb comes right after ("in two hours
# that I landed", "friday saying happy birthday", "next week about the
# offsite"): at the end of the request they are part of the message ("text mom
# I'll be there in ten minutes", "text Sam the weather for tomorrow").
_HOURS = r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
_SEND_TIME = re.compile(
    r"\b(?:later|tonight|this\s+(?:evening|afternoon))\b"
    r"|\bat\s+\d|\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)\b|\bnoon\b|\bmidnight\b"
    r"|\b(?:tomorrow|tmrw|tmrow|tomorow|mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?\s+"
    r"(?:morning|afternoon|evening|night|at|saying|to\s+say)\b"
    r"|\bin\s+(?:an?|\d+|a\s+few)\s+(?:min(?:ute)?s?|hours?)\b|\b(?:on|next|this)\s+(?:mon|tue|wed|thu|fri|sat|sun)"
    r"|\b(?:at\s+(?:" + _HOURS + r")(?:\s+(?:o['’]?clock|thirty|fifteen|forty[\s-]?five))?(?:\s*(?:am|pm))?"
    r"|in\s+(?:a\s+couple(?:\s+of)?|half\s+an|" + _HOURS + r"|fifteen|twenty|thirty|forty[\s-]?five|ninety)"
    r"\s+(?:min(?:ute)?s?|hours?))(?:\s+(?:today|tomorrow))?"
    r"\s+(?:that|saying|to\s+say|te+x+t|e-?mail|message|send|tell)\b"
    r"|(?<!\bfor\s)(?<!\babout\s)(?<!\bof\s)(?<!\band\s)\bnext\s+week\s+(?:about|saying|to\s+say)\b",
    re.I)
_SCHEDULE_ASK = re.compile(
    r"\b(?:schedule|scedule|shedule)\s+(?:a|an|the|this|that|my|it|me)?\s*(?:text|e-?mail|message|send|it|this)\b"
    r"|\bsend\s+(?:it|this|that)\s+(?:later|tonight)\b", re.I)
_REMEMBER_ASK = re.compile(
    r"\b(?:remember|save|note|keep\s+in\s+mind|don['’]?t\s+forget|store|memori[sz]e|keep\s+track|"
    r"update\s+(?:that|it|this|my)|correct\s+(?:that|it|this)|from\s+now\s+on|for\s+(?:the\s+)?future|"
    r"call\s+me)\b", re.I)
_BROAD_FORGET = re.compile(
    r"\b(?:everything|all|anything|every|whole|entire|any)\b|\b(?:from|in|about)\s+(?:my\s+)?"
    r"(?:mail|e-?mails?|inbox|messages?|texts?|notes?|calendar|history)\b", re.I)
_STOP = frozenset("the a an my me i to of for and that this is am are was it be you your about from "
                  "please pls forget remember".split())

_BULK_SORT = re.compile(r"\b(?:sort|organi[sz]e|reorgani[sz]e|tidy|clean\s+up|group|separate)\b", re.I)
_TIMERS = re.compile(r"\b(?:timers?|alarms?|stopwatch)\b", re.I)
_SCHEDULE_ITEMS = re.compile(r"\b(?:events?|meetings?|appointments?|class(?:es)?|calendar|remind\w*|"
                             r"to-?dos?|tasks?)\b", re.I)

_SEND_CATEGORIES = frozenset({"email_send", "messages_send", "scheduled_send", "chats_send"})
_DELETE_TOOLS = frozenset({"cancel_event", "clear_reminders", "clear_past_reminders", "delete_path",
                           "delete_knowledge", "cancel_scheduled_send", "clear_memory", "forget",
                           "delete_note"})
_IMMEDIATE_SENDS = frozenset({"send_message", "send_email", "send_chat"})


def _words(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z0-9]+", (text or "").casefold())
            if len(w) > 2 and w not in _STOP}


def _kind(tool, args: dict) -> str:
    """send | delete | move | write for an effectful call."""
    if tool.category in _SEND_CATEGORIES:
        return "send"
    if tool.name in _DELETE_TOOLS or tool.category == "fs_delete":
        return "delete"
    if tool.name == "manage_timers" and str(args.get("action") or "").startswith("cancel"):
        return "delete"
    if tool.name in {"move_path", "update_event"} or (tool.name == "organize_files" and args.get("confirm")):
        return "move"
    return "write"


def _asks_chat_send(text: str, args: dict) -> bool:
    """For send_chat: "post" as the verb, or the app as the verb followed by
    the very chat or person this call sends to and then its message
    ("whatsapp Sam I'm running late", "Slack Jo that the build is fixed",
    "…and whatsapp it to Sam"). "whatsapp mom chat history" is not a send."""
    to = str(args.get("to") or "").strip().lstrip("#@").split()
    app_verb = to and re.compile(_CHAT_LEAD + _CHAT_APP + r"\s+(?P<it>(?:it|that|this)\s+to\s+)?[#@]?"
                                 + r"\s+".join(map(re.escape, to)) + r"(?![\w'’])", re.I)
    for start in [0, *(m.end() for m in _CLAUSE.finditer(text))]:
        if _CHAT_POST.match(text, start):
            return True
        head = app_verb and app_verb.match(text, start)
        if head and (head.group("it") or _words(text[head.end():]) & _words(str(args.get("text") or ""))):
            return True
    return False


# Only in a build that leaves a chat app out (WhatsApp in a release build):
# the person's words name another way to send. Words like "whatsapp message"
# name WhatsApp, not Messages, so they are taken out before looking.
_LEFT_OUT_NOUN = r"\s+(?:te+x+ts?|messages?|msgs?|chats?|dms?)\b"
_MESSAGES_APP = re.compile(r"\b(?:i\s?message|sms|messages|te+x+t(?:s|ing|ed)?|txt)\b", re.I)
_MAIL_APP = re.compile(r"\b(?:e-?mail(?:s|ed|ing)?|mail|gmail|inbox)\b", re.I)


def _names_send_app(tool, args: dict, text: str) -> bool:
    """Whether `text` names the app this send goes out on."""
    from service.platforms import base
    if tool.category == "chats_send":
        app = str(args.get("app") or "").strip().casefold()
        return app in base.PLATFORM_IDS and bool(re.search(base.app_pattern((app,)), text, re.I))
    for pid in base.LEFT_OUT_APPS:
        text = re.sub(base.app_pattern((pid,)) + _LEFT_OUT_NOUN, " ", text, flags=re.I)
    channel = str(args.get("channel") or "").strip().casefold() if tool.category == "scheduled_send" else ""
    if tool.category == "email_send" or channel == "email":
        return bool(_MAIL_APP.search(text))
    return bool(_MESSAGES_APP.search(text))


# Where the left-out app is the way to send, not something the message talks
# about. Quoted words and anything after a colon are the message.
_QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|‘[^’]*’|(?<!\w)'[^'\n]*'(?!\w)|:[^\n]*")
# Where the message starts inside a sentence: "saying", "asking", "that I…",
# "to say". "send that on WhatsApp" is the object, not the message.
_THAT = r"that(?!\s+(?:to|on|via|over|through|thru|by|in|with|using)\b)"
_MESSAGE_MARK = re.compile(r"\b(?:saying|says|said|asking|telling|whether|to\s+say|" + _THAT + r")\b", re.I)
# "tell Sam to call me on WhatsApp": a "to" and a verb after the person is what
# they are asked to do, so the message. "send it to Sam" is not ("Sam" is not
# on this list).
_TO_VERB = (r"to\s+(?:add|ask|be|bring|buy|call|check|come|confirm|do|drop|email|facetime|find|follow|"
            r"forward|get|give|go|grab|help|join|keep|leave|let|look|make|meet|message|move|pay|phone|"
            r"pick|ping|post|put|reach|read|remind|reply|ring|save|say|see|send|set|share|sign|speak|"
            r"start|stop|take|talk|tell|text|try|update|use|video|wait|write)")
# The few words after a send verb that can still say who or how ("tell mom on
# WhatsApp …", "send it to Sam via WhatsApp") end where the message starts: a
# comma, a message mark, "to <verb>", or a subject ("tell mom I'll call her…").
_MESSAGE_START = re.compile(
    r"[,.!?;\n]|\b(?:saying|say|says|said|asking|ask|telling|whether|if|about|because|so|" + _THAT + r"|"
    + _TO_VERB + r"|i|im|we|he|she|they|you|there|it['’]s|is|are|was|were|will|can|"
    r"(?:i|we|he|she|they|you|there)['’]\w+|(?:is|are|was|were|won|don|doesn|can)n?['’]t)\b", re.I)
# "draft a WhatsApp to Sam" asks for a WhatsApp too, sent later by "send it".
_SEND_HEAD = re.compile(_SEND_VERBS.pattern + r"|\b(?:post|draft|compose|write)\b", re.I)
# Where a new request can start inside a sentence: its start, after a comma,
# "and", "then", "or", "also", and any "please" or "can you".
_REQUEST_START = re.compile(
    r"(?:^|,|\b(?:and|then|or|also)\b)\s*(?:(?:please|pls|just|also|now|(?:can|could|would|will)\s+you|"
    r"go\s+ahead\s+and)\s+)*", re.I)
# Verbs whose first word is who gets it ("tell the family WhatsApp group …").
_TO_WHOM_VERB = re.compile(r"(?:te+x+t|txt|message|msg|dm|tell|notify|ping|imessage)$", re.I)
# The bare verbs that name Messages unless WhatsApp is their channel ("text Sam
# on WhatsApp that…" is a WhatsApp send).
_BARE_MESSAGES_VERB = re.compile(r"(?:te+x+t|txt|message|msg)$", re.I)
# Things about the app, not a send on it: "a WhatsApp group", "WhatsApp is down".
_APP_THING = (r"(?:group|groups|account|number|call|calls|video|status|link|invite|web|desktop|business|"
              r"backup|screenshot|update|history)\b")
_APP_STATE = (r"(?:is|isn['’]t|was|wasn['’]t|has|had|does|doesn['’]t|did|didn['’]t|keeps|kept|won['’]t|"
              r"will|works|worked|can|can['’]t|says|said)\b")
_DET = r"(?:the|my|our|their|his|her|your|a|an|[\w]+['’]s)"
# Words that may close a request after its channel: "… via WhatsApp please".
_FILLER = r"(?:\s+(?:please|pls|now|right\s+now|asap|thanks|thank\s+you|for\s+me|too|instead))*\W*$"
# What a trailing "on WhatsApp" belongs to when it is the message: a call, a
# chat or a send that happens there ("I'll call her on WhatsApp", "he's on
# WhatsApp", "I sent the photos on WhatsApp", "to send me the pics on WhatsApp").
_ON_APP_CONTENT = re.compile(
    r"(?:\b(?:call(?:s|ed|ing)?|ring(?:s|ing)?|rang|phon(?:e|es|ed|ing)|video\s+call(?:s|ed|ing)?|"
    r"facetim(?:e|es|ed|ing)|te+x+t(?:s|ed|ing)?|messag(?:e|es|ed|ing)|ping(?:s|ed|ing)?|"
    r"reach(?:es|ed|ing)?|talk(?:s|ed|ing)?|chat(?:s|ted|ting)?|speak(?:s|ing)?|spoken?|add(?:s|ed|ing)?|"
    r"find(?:s|ing)?|found|follow(?:s|ed|ing)?|see(?:s|n|ing)?|saw|meet(?:s|ing)?|met|"
    r"send(?:s|ing)?|sent|shar(?:e|es|ed|ing)|post(?:s|ed|ing)?|forward(?:s|ed|ing)?|"
    r"repl(?:y|ies|ied|ying)|answer(?:s|ed|ing)?)\b"
    r"(?:\s+[\w'’]+){0,4}"
    r"|(?:\b(?:be|been|being|is|are|am|was|were|isn['’]t|aren['’]t|wasn['’]t|weren['’]t)|['’](?:s|m|re))"
    r"(?:\s+(?:also|still|now|not|already|always|only|never|definitely|usually))?)\s*$", re.I)


@functools.lru_cache(maxsize=None)
def _channel_patterns(app: str) -> dict[str, re.Pattern]:
    """For `app`, each place a request can name it as the way to send.

    verb: the app as the verb at the start of a clause ("whatsapp Sam…").
    to_whom: who gets it, as a send verb's first words ("tell the family
    WhatsApp group…"). way: the words right after a send verb ("on WhatsApp",
    "via the family WhatsApp group", "to Sam's WhatsApp", "a WhatsApp", "the
    WhatsApp message"; "from", "of" and "about" the app are the message's:
    "send Sam the address from the WhatsApp chat"). up_front: "on WhatsApp,
    tell Sam…". use: "use WhatsApp to tell Sam…". via_end and on_end: the
    request's last words ("… via WhatsApp", "… on WhatsApp please")."""
    not_about = r"(?<!\bfrom\s)(?<!\bof\s)(?<!\babout\s)"
    return {
        "verb": re.compile(_CHAT_LEAD + app + r"(?=\s+[#@]?[\w'’])(?!\s+" + _APP_STATE + r")(?!\s+"
                           + _APP_THING + r")", re.I),
        "to_whom": re.compile(_DET + r"\s+(?:[\w'’-]+\s+)?" + app + r"\s+(?:group|chat)s?\b"
                              r"(?!\s+(?:link|invite|name|photo|picture|pic|icon|description|settings|admin|"
                              r"members?|history|export|backup)\b)", re.I),
        "way": re.compile(
            r"\b(?:on|via|through|thru|over|by|in|into|to|using|with)\s+(?:" + _DET + r"\s+(?:[\w'’-]+\s+)?)?"
            + app + r"|" + not_about + r"\b(?:a|an)\s+" + app + r"(?!\s+" + _APP_THING + r")"
            + r"|" + not_about + r"\b(?:a|an|the)\s+" + app + _LEFT_OUT_NOUN, re.I),
        "up_front": re.compile(r"(?:on|via|over|through|thru|using|by)\s+(?:the\s+|my\s+)?" + app
                               + r"(?:\s*,|\s+(?=" + _SEND_HEAD.pattern + r"))", re.I),
        "use": re.compile(r"\b(?:use|using|open)\s+(?:the\s+|my\s+)?" + app + r"(?:\s+app)?\s+(?:to|and)\s+"
                          r"(?=" + _SEND_HEAD.pattern + r")", re.I),
        "via_end": re.compile(r"\b(?:via|over|through|thru|using)\s+(?:the\s+|my\s+)?" + app
                              + r"(?:\s+app)?" + _FILLER, re.I),
        "on_end": re.compile(r"\bon\s+(?:the\s+|my\s+)?" + app + r"(?:\s+app)?" + _FILLER, re.I),
    }


def _left_out_channel(pid: str, text: str) -> str | None:
    """Whether `text` asks to send on left-out app `pid`: None when it does
    not, else `text` without its quoted words and without a bare "text" or
    "message" whose channel the app is, for the check that the person also
    named another app.

    The app is the channel as the verb at the start of a clause ("whatsapp
    Sam I'm late", "…, or whatsapp him"); after a preposition that belongs to
    the send ("message Sam on WhatsApp", "send it via whatsapp", "reply to
    Sam's WhatsApp"); as the send's noun ("send Sam a WhatsApp"); as who gets
    it ("tell the family WhatsApp group …"); in front ("on WhatsApp, tell
    Sam …", "use WhatsApp to tell Sam …"); or at the end ("tell Sam I'm late
    via WhatsApp", "… on WhatsApp" unless the message calls, chats or sends
    there). A mention inside the message is not a request for the app: "tell
    mom I'll call her on WhatsApp tonight", "ask Sam if he's on WhatsApp",
    "tell Sam to add me to the WhatsApp group", "post in #ops that whatsapp is
    down". A send verb inside the message ("tell Sam I sent it on WhatsApp")
    is not the request's."""
    from service.platforms import base
    find = _channel_patterns(base.app_pattern((pid,)))
    text = _QUOTED.sub(" ", text or "")
    out, asked = [], False
    for sentence in re.split(r"([.!?;\n]+)", text):
        mark = _MESSAGE_MARK.search(sentence)
        head = sentence[:mark.start()] if mark else sentence
        starts = [0, *(m.end() for m in re.finditer(r",|\b(?:and|then|or|also)\b", head, re.I))]
        found = any(find["verb"].match(head, start) for start in starts)
        request_starts = [m.end() for m in _REQUEST_START.finditer(sentence)]
        # Where the app comes before the send verb: that verb is the one it names.
        before = find["use"].search(head) or next(
            (hit for start in request_starts if (hit := find["up_front"].match(head, start))), None)
        verbs, channel_verbs, message_from = [], [], len(sentence)
        starts_set = set(request_starts)
        for send in _SEND_HEAD.finditer(sentence):
            if send.start() >= message_from and send.start() not in starts_set:
                continue        # a send inside the message: "tell Sam I sent it on WhatsApp"
            verbs.append(send)
            said = send.group()
            if before and send.start() >= before.end() and not channel_verbs:
                channel_verbs.append(send)
            if said[:3].casefold() in ("ask", "let"):
                # "ask Sam on WhatsApp if…": who and how sit inside the match.
                if find["way"].search(said.split(None, 1)[1]):
                    channel_verbs.append(send)
                if said[:3].casefold() == "ask":
                    message_from = send.end()
                    continue
            window = sentence[send.end():send.end() + 160]
            stop = _MESSAGE_START.search(window)
            message_from = send.end() + (stop.start() if stop else len(window))
            span = " ".join(window[:stop.start() if stop else len(window)].split()[:7])
            if find["way"].search(span) or (_TO_WHOM_VERB.match(said) and find["to_whom"].match(span)):
                channel_verbs.append(send)
        found = found or bool(channel_verbs)
        if verbs and not found:
            tail_from = max(len(sentence) - 300, 0)
            on = find["on_end"].search(sentence, tail_from)
            if find["via_end"].search(sentence, tail_from) or (
                    on and message_from < on.start()
                    and not _ON_APP_CONTENT.search(sentence[max(message_from, on.start() - 200):on.start()])):
                found = True
                channel_verbs.append(verbs[-1])
        if found:
            asked = True
            for send in sorted(set(channel_verbs), key=lambda m: -m.start()):
                if _BARE_MESSAGES_VERB.match(send.group()):
                    sentence = sentence[:send.start()] + " " + sentence[send.end():]
        out.append(sentence)
    return "".join(out) if asked else None


_BARE_SEND = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|yes|yeah|yep|sure|please|pls|just|go\s+ahead(?:\s+and)?|and|then|now|great|perfect)"
    r"[,!.\s]+)*send\s*(?:it|that|this|them|those|the\s+(?:message|text|note|draft))?"
    r"(?:\s+(?:now|please|pls|then|anyway|off|over|right\s+now|for\s+me|already))*[\s.!]*$", re.I)


def _left_out_app_asked(tool, args: dict, prompt: str, previous_user: str) -> str:
    """In a build without WhatsApp: "WhatsApp" when the person asked to send
    on it and did not also name the app this send goes out on, else "". The
    request decides; the previous message only when the request is a bare
    answer or go-ahead ("yes", "Sam Lee", "ok send it") with no recipient or
    app of its own. What the call's own text says never decides: the request's
    shape does."""
    from service.platforms import base
    if not base.LEFT_OUT_APPS:
        return ""
    own = (_SEND_VERBS.search(prompt or "") and not _BARE_SEND.match(prompt or "")) \
        or base.names_chat_app(prompt)
    for text in [prompt] if own else [prompt, previous_user]:
        for pid in base.LEFT_OUT_APPS:
            if not re.search(base.app_pattern((pid,)), text or "", re.I):
                continue
            cleaned = _left_out_channel(pid, text)
            if cleaned is None or _names_send_app(tool, args, cleaned):
                return ""
            return base.APP_LABELS[pid]
    return ""


def _answers_send_offer(prompt: str, last_assistant: str, *, chat: bool = False) -> bool:
    """A short reply to the assistant's own question about a send ("Who should
    I text it to?" -> "dad"; "Messages or email?" -> "messages"). `chat`:
    for send_chat, an offer to post or to Slack/WhatsApp/Discord counts too
    ("Should I post that to #design?" -> "yes, in #design"), never a decline."""
    from service.router.model_led import _DECLINE, continuation_send_exemption
    if continuation_send_exemption(prompt, last_assistant):
        return True
    if not last_assistant or "?" not in last_assistant or len(prompt.split()) > 6:
        return False
    question = last_assistant[last_assistant.rfind(".", 0, last_assistant.rfind("?")) + 1:]
    offered = _SEND_VERBS.search(question) or (chat and _CHAT_OFFER.search(question)
                                               and not _DECLINE.search(prompt))
    return bool(offered) and not _DELETE_VERBS.search(prompt)


def read_only_question(prompt: str) -> bool:
    """A question that asks for information and names no action:
    "what's on my calendar?", "did you send it?"."""
    text = prompt or ""
    if _STATUS_QUESTION.match(text):
        return True
    asks = bool(_QUESTION_HEAD.match(text))
    return asks and not (_WRITE_VERBS.search(text) or _SEND_VERBS.search(text)
                         or _DELETE_VERBS.search(text) or _MOVE_VERBS.search(text))


def _asks_at_its_own_card(tool) -> bool:
    """Calls a question may still reach: skill and MCP tools. The user answers
    each one at its card in every access mode, and no standing grant skips it
    (policy._ALWAYS_CONFIRM_EXTENSION). Nothing else: shell commands,
    AppleScript and app controls stay stopped on a question."""
    from service.safety.policy import OPAQUE_ACTION_CATEGORIES
    return tool.category in OPAQUE_ACTION_CATEGORIES


def _answers_own_question(prompt: str, last_assistant: str) -> bool:
    """The user is replying to the assistant, not asking something new: a bare
    assent to its closing offer ("Should I set a reminder?" -> "ok do"), or a
    short "how about 6pm" to its closing open question ("What time?"). The
    assistant's reply has to END with that question, and "did you send it?"
    never counts. Only the read-only-question stop is lifted; every other
    stop still runs."""
    if not last_assistant or _STATUS_QUESTION.match(prompt or ""):
        return False
    from service.router.model_led import answers_offer, continuation_send_exemption
    if answers_offer(prompt, last_assistant) or continuation_send_exemption(prompt, last_assistant):
        return True
    if not _ANSWER_HEAD.match(prompt) or len(prompt.split()) > 6:
        return False
    end = last_assistant.rfind("?")
    if end < 0 or re.search(r"[A-Za-z0-9]", last_assistant[end + 1:]):
        return False
    question = re.split(r"(?<=[.!?\n])\s+", last_assistant[:end + 1].strip())[-1]
    return bool(_OPEN_QUESTION.match(question))


def problem(tool, args: dict, prompt: str, *, previous_user: str = "", last_assistant: str = "") -> str | None:
    """Why this model-led call must not run, as a tool result, or None."""
    from service.router.model_led import effectful_call
    args = args if isinstance(args, dict) else {}
    if tool is None or not effectful_call(tool, args):
        return None
    name = tool.name
    said = f"{prompt} {previous_user}".strip()

    def stop(why: str, instead: str) -> str:
        return (f"({name} was NOT run: {why}. Nothing was changed or sent; do not say it ran. "
                f"{instead})")

    if (read_only_question(prompt) and not _asks_at_its_own_card(tool)
            and not _answers_own_question(prompt, last_assistant)):
        return stop("the user asked a question and did not ask for any action",
                    "Answer the question from reads only; offer the action if it would help.")
    kind = _kind(tool, args)
    if kind == "send" and (left_out := _left_out_app_asked(tool, args, prompt, previous_user)):
        from service.platforms.base import not_in_build
        return stop(f"the user asked for {left_out}, and {not_in_build(left_out)[:-1]}",
                    f'Tell the user in one sentence: "{not_in_build(left_out)}" Do not send it '
                    f"through another app unless they name that app.")
    if name == "schedule_send":
        # "text Sam at 6pm tonight saying I'm leaving now": a "now" that comes
        # after the send time belongs to the message, not to when it goes.
        now, timed = _IMMEDIATE.search(prompt), _SEND_TIME.search(prompt)
        if now and not _SCHEDULE_ASK.search(prompt) and not (timed and timed.start() < now.start()):
            return stop("the user asked to send it now, not later",
                        "Use send_message or send_email for an immediate send, or ask when it should go.")
        if not (_SEND_TIME.search(said) or _SCHEDULE_ASK.search(said)):
            return stop("the user named no later send time",
                        "If the user gave any time or day for it, ask them when it should go and "
                        "do not send it now. If they gave none, use send_message or send_email.")
    if name in _IMMEDIATE_SENDS and _SCHEDULE_ASK.search(prompt):
        return stop("the user asked to schedule it for later",
                    "Use schedule_send with the time they gave, or ask what time they meant.")
    if name == "forget":
        query = str(args.get("query") or "")
        if _BROAD_FORGET.search(query) or _BROAD_FORGET.search(prompt):
            return stop("forget removes one fact the user names; it cannot forget a whole source, topic "
                        "or everything",
                        "Tell the user that broad scope is not supported here, and offer to forget "
                        "specific facts one by one (they can review memories with /memory).")
        if not _words(query) & _words(said):
            return stop("its query does not match what the user asked to forget",
                        "Call forget with the user's own words for the fact, or ask which fact they mean.")
    if name == "clear_memory" and not re.search(r"\b(?:clear|erase|wipe|delete)\s+(?:all\s+)?(?:of\s+)?"
                                                 r"(?:my\s+|your\s+)?memor", prompt, re.I):
        return stop("the user did not ask to erase all memory", "Ask the user what they want removed.")
    if name == "remember" and not _REMEMBER_ASK.search(said):
        return stop("the user did not ask Harbor to remember this",
                    "Reply to what they said; offer to remember it only if it seems useful.")
    chat = tool.category == "chats_send"
    if kind == "send" and not (_SEND_VERBS.search(said)
                               or (chat and any(_asks_chat_send(t, args) for t in (prompt, previous_user)))
                               or _answers_send_offer(prompt, last_assistant, chat=chat)):
        return stop("the user did not ask for anything to be sent", "Ask before sending anything.")
    if kind == "delete" and not (_DELETE_VERBS.search(said)
                                 or (name == "cancel_scheduled_send" and _UNSEND_WORDS.search(said))):
        return stop("the user did not ask for anything to be deleted or cancelled",
                    "Ask before deleting anything.")
    if kind == "delete" and name in {"clear_reminders", "clear_past_reminders"} and \
            not re.search(r"\b(?:remind\w*|to-?dos?|tasks?|overdue|old\s+ones)\b", said, re.I):
        return stop("the user did not name reminders", "Delete only what the user named (timers: manage_timers).")
    if kind == "delete" and name in {"cancel_event", "clear_reminders", "clear_past_reminders"} \
            and _TIMERS.search(prompt) and not _SCHEDULE_ITEMS.search(prompt):
        return stop("the user asked about timers, not calendar events or reminders",
                    "Use manage_timers for timers and alarms.")
    if name == "move_path" and _BULK_SORT.search(prompt) and not re.search(r"\bmove\b", prompt, re.I):
        return stop("sorting or organizing a folder is organize_files, which previews first",
                    "Call organize_files for the folder (its preview changes nothing).")
    if kind == "move" and not (_MOVE_VERBS.search(said)
                               or (name == "update_event" and _EVENT_CHANGE.search(said))):
        return stop("the user did not ask for anything to be moved or rescheduled",
                    "Ask before moving anything.")
    return None

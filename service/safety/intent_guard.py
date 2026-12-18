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

Linux has one more stop, and it is the only place that can let its call through:
lock_or_sleep. policy.decide() refuses it everywhere until this module has found
the request in the words of the message being answered (lock_asked).
"""
from __future__ import annotations

import functools
import re

from service import hostplatform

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
# Words that give the text before a mention of the app a clause of its own, so
# the mention is the message's ("I'll explain on WhatsApp", "the photos are up
# on WhatsApp", "to hop on WhatsApp", "I uploaded the video on WhatsApp"): a
# subject pronoun, an auxiliary, a pronoun's contraction, "to" before anything
# but a recipient ("to Sam", "to him"; a capital counts as a name, so this one
# pattern is case-sensitive there only), or a past-tense verb.
_CLAUSE_WORD = re.compile(
    r"(?i:\b(?:i|we|he|she|they|you|am|is|are|was|were|be|been|being|will|would|can|could|shall|should|may|"
    r"might|must|do|does|did|have|has|had)\b"
    r"|\b(?:i|we|he|she|they|you|it|that|there|here|who|what)['’]\w+"
    r"|\b\w+n['’]t\b|\b\w{3,}ed\b)"
    r"|(?i:\bto\s+)(?![A-Z][a-z]|\w+['’]s\b|(?i:(?:him|her|them|me|us|it|this|that|mom|dad|everyone|the|my|"
    r"our|his|their|your)\b))")
# A verb of calling, sending or posting: "I'll send the photos via WhatsApp"
# and "to call me via WhatsApp" are the message's.
_CALL_OR_SEND = re.compile(
    r"\b(?:(?:call|ring|phone|facetime|video|te+x+t|message|msg|dm|send|share|post|forward|ping|chat|talk|"
    r"speak|reach|add|find|follow|meet|see)(?:s|es|d|ed|ing|ted|ting|n)?|rang|sent|found|met|saw|spoke|"
    r"repl(?:y|ies|ied|ying))\b", re.I)
# The app declined: "not on WhatsApp", "instead of WhatsApp", "rather than
# using WhatsApp", "don't whatsapp him". Never the channel.
_DECLINED = (r"(?:\bnot|n['’]t|\binstead\s+of|\brather\s+than)\s+"
             r"(?:(?:on|via|over|through|thru|using|use|by|with|in)\s+)?(?:(?:the|my|a|an)\s+)?")
# Someone the message goes to, already named before a "to": "send Sam the link
# to the WhatsApp group" sends the link to Sam, not to the group.
_RECIPIENT = re.compile(r"\b[A-Z][a-z]|\b(?i:him|her|them|me|us|mom|dad)\b")


def _short_no_clause(text: str) -> bool:
    """At most three words, none of them giving `text` a clause of its own:
    "Sam hi", "Sam the address", but not "Sam I'll explain" or "Sam to hop"."""
    if len(text) > 120:
        return False
    words = text.split()
    return len(words) <= 3 and not _CLAUSE_WORD.search(text)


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
            # "a quick WhatsApp": the app is the thing sent only when it ends the words or a message
            # follows; "a good WhatsApp alternative" and "a new WhatsApp feature is out" are content.
            + r"|" + not_about + r"\b(?:a|an)\s+[\w'’-]+\s+" + app
            + r"(?=\s*$|\s*[:,\"“]|\s+(?:to|saying|that|message|msg|text)\b)"
            + r"|" + not_about + r"\b(?:a|an|the)\s+" + app + _LEFT_OUT_NOUN, re.I),
        "up_front": re.compile(r"(?:on|via|over|through|thru|using|by)\s+(?:the\s+|my\s+)?" + app
                               + r"(?:\s*,|\s+(?=" + _SEND_HEAD.pattern + r"))", re.I),
        "use": re.compile(r"\b(?:use|using|open)\s+(?:the\s+|my\s+)?" + app + r"(?:\s+app)?\s+(?:to|and)\s+"
                          r"(?=" + _SEND_HEAD.pattern + r")", re.I),
        "via_end": re.compile(r"\b(?:via|over|through|thru|using)\s+(?:the\s+|my\s+)?" + app
                              + r"(?:\s+app)?" + _FILLER, re.I),
        "on_end": re.compile(r"\bon\s+(?:the\s+|my\s+)?" + app + r"(?:\s+app)?" + _FILLER, re.I),
        "declined": re.compile(_DECLINED + app, re.I),
    }


def _left_out_channel(pid: str, text: str) -> str | None:
    """Whether `text` asks to send on left-out app `pid`: None when it does
    not, else `text` without its quoted words and without a bare "text" or
    "message" whose channel the app is, for the check that the person also
    named another app.

    The app is the channel as the verb at the start of a clause ("whatsapp
    Sam I'm late", "…, or whatsapp him"); after a preposition that belongs to
    the send ("message Sam on WhatsApp", "send it via whatsapp", "reply to
    Sam's WhatsApp"; at most three words, none giving a clause of its own,
    between the verb and the preposition: "send Sam the address on
    WhatsApp"); as the send's noun ("send Sam a quick WhatsApp"); as who gets
    it ("tell the family WhatsApp group …", "send it to our WhatsApp group");
    in front ("on WhatsApp, tell Sam …", "use WhatsApp to tell Sam …"); or at
    the end ("tell Sam I'm late via WhatsApp" unless that clause calls, sends
    or posts there; "… on WhatsApp" only after at most three words with no
    clause of their own: "tell Sam hi on WhatsApp"). A mention inside the
    message is not a request for the app: "tell Sam I'll explain on
    WhatsApp", "tell Sam to hop on WhatsApp", "ask Sam if he's on WhatsApp",
    "send Sam the link to the WhatsApp group", "post in #ops that whatsapp is
    down". Nor is the app declined ("text him instead, not on WhatsApp"). A
    send verb inside the message ("tell Sam I sent it on WhatsApp") is not
    the request's. A bare "text" or "message" is taken out only when the app
    follows its recipient directly ("text Sam on WhatsApp that …"), never for
    a mention at the end alone: "text Sam the address on WhatsApp" names
    Messages too, so it is unclear and goes through."""
    from service.platforms import base
    find = _channel_patterns(base.app_pattern((pid,)))
    text = find["declined"].sub(" ", _QUOTED.sub(" ", text or ""))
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
        # channel_verbs: the sends the app is the channel of. direct: those whose
        # own "text" or "message" is taken out (the app follows the recipient).
        verbs, channel_verbs, direct, message_from = [], [], [], len(sentence)
        starts_set = set(request_starts)
        for send in _SEND_HEAD.finditer(sentence):
            if send.start() >= message_from and send.start() not in starts_set:
                continue        # a send inside the message: "tell Sam I sent it on WhatsApp"
            verbs.append(send)
            said = send.group()
            if before and send.start() >= before.end() and not channel_verbs:
                channel_verbs.append(send)
                direct.append(send)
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
            way = find["way"].search(span)
            lead = span[:way.start()] if way else ""
            # "to" the app: only where it is who gets the message ("send it to
            # our WhatsApp group"), never "invite Sam to the WhatsApp group".
            if way and _short_no_clause(lead) and not (way.group()[:2].casefold() == "to" and (
                    _RECIPIENT.search(lead) or said.casefold() == "invite")):
                channel_verbs.append(send)
                if len(lead.split()) <= 1:
                    direct.append(send)
            elif _TO_WHOM_VERB.match(said) and find["to_whom"].match(span):
                channel_verbs.append(send)
                direct.append(send)
        found = found or bool(channel_verbs)
        if verbs and not found:
            # The request's last words. Neither form takes the person's own
            # "text" or "message" out: with one of those it is unclear.
            tail_from = max(len(sentence) - 300, verbs[-1].end())
            via = find["via_end"].search(sentence, tail_from)
            on = find["on_end"].search(sentence, tail_from)
            if via:
                lead = sentence[verbs[-1].end():via.start()]
                opens = _CLAUSE_WORD.search(lead)
                found = not (opens and _CALL_OR_SEND.search(lead, opens.start()))
            elif on:
                found = _short_no_clause(sentence[verbs[-1].end():on.start()])
        if found:
            asked = True
            for send in sorted(set(direct), key=lambda m: -m.start()):
                if _BARE_MESSAGES_VERB.match(send.group()):
                    sentence = sentence[:send.start()] + " " + sentence[send.end():]
        out.append(sentence)
    return "".join(out) if asked else None


# A go-ahead that reads the message before it: "send it", "ok send it", and a
# short lead clause before a comma ("looks good, send it", "yes, send it to
# him"). The lead is at most four words and names no app, send verb or person.
_BARE_SEND = re.compile(
    r"^\W*(?:(?P<lead>[\w'’]+(?:\s+[\w'’]+){0,3})\s*[,!.;]+\s*)?"
    r"(?:(?:ok(?:ay)?|yes|yeah|yep|sure|please|pls|just|go\s+ahead(?:\s+and)?|and|then|now|great|perfect)"
    r"[,!.\s]+)*send\s*(?:it|that|this|them|those|the\s+(?:message|text|note|draft))?"
    r"(?:\s+to\s+(?:him|her|them))?"
    r"(?:\s+(?:now|please|pls|then|anyway|off|over|right\s+now|for\s+me|already))*[\s.!]*$", re.I)
_GO_AHEAD_WORDS = frozenset("ok okay yes yeah yep sure great perfect cool nice good fine thanks alright right "
                            "done lovely awesome excellent".split())


def _bare_send(prompt: str) -> bool:
    """Whether `prompt` is a bare go-ahead to send, with no app or person of its own."""
    hit = len(prompt) <= 200 and _BARE_SEND.match(prompt)
    if not hit:
        return False
    lead = hit.group("lead") or ""
    words = lead.split()
    # A name: a capital after the first word, or a capitalized lone word that is
    # not a go-ahead ("Sam, send it").
    named = any(w[:1].isupper() and w[1:2].islower() for w in words[1:]) or (
        len(words) == 1 and words[0][:1].isupper() and words[0].casefold() not in _GO_AHEAD_WORDS)
    return not (named or _SEND_VERBS.search(lead) or _MESSAGES_APP.search(lead) or _MAIL_APP.search(lead)
                or re.search(_CHAT_APP, lead, re.I))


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
    own = (_SEND_VERBS.search(prompt or "") and not _bare_send(prompt or "")) \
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


def _asks_at_its_own_card(tool, args: dict) -> bool:
    """Calls a question may still reach: skill and MCP tools. The user answers
    each one at its card in every access mode, and no standing grant skips it
    (policy._ALWAYS_CONFIRM_EXTENSION). Nothing else: shell commands,
    AppleScript and app controls stay stopped on a question, and so do the
    bundled volume and playback controls that change something, which run
    without a card (policy.bundled_control)."""
    from service.safety.policy import OPAQUE_ACTION_CATEGORIES, bundled_control
    return (tool.category in OPAQUE_ACTION_CATEGORIES
            and bundled_control(tool.name, args) != "change")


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


_COMPUTER = (r"(?:(?:my|the|this)\s+)?(?:linux\s+)?(?:computer|pc|laptop|notebook|machine|desktop|workstation"
             r"|system|session|screen)(?!\s*['’]s\b)")
# How a request to Harbor may begin, before the verb. No "how do I", no "tell Sam to".
_ASK_LEAD = (r"(?:(?:hey|hi|ok(?:ay)?|so|um+|uh+|yes|yeah|harbor|please|pls|just|also|now|then|and|go\s+ahead\s+and|"
             r"(?:can|could|would|will)\s+you|i\s+(?:want|need|would\s+like)\s+you\s+to|i['’]d\s+like\s+you\s+to|"
             r"you\s+can|let['’]?s)\s+)*")
_LOCK_ASK = {
    "lock": re.compile(_ASK_LEAD + r"lock\s+(?:up\s+)?" + _COMPUTER + r"\b", re.I),
    "sleep": re.compile(_ASK_LEAD + r"(?:(?:sleep|suspend)\s+" + _COMPUTER + r"\b|(?:put|send)\s+" + _COMPUTER
                        + r"\s+(?:in)?to\s+sleep\b|make\s+" + _COMPUTER + r"\s+(?:go\s+to\s+)?sleep\b"
                        r"|(?:suspend|(?:go\s+to\s+)?sleep)(?:\s+(?:now|please))*\s*$)", re.I)}
# Words after which "lock the computer" may be the text of something else: a reminder, a
# message, a note. Then only a new sentence counts as a new request.
_TEXT_FOLLOWS = re.compile(
    r"\b(?:remind\w*|te+x+t|tell|say|saying|says|ask|message|msg|e-?mail|mail|write|draft|type|note|add|"
    r"create|schedule|reply|post|send|translate|summari[sz]e|read|explain|search|find|play|event|task)\b", re.I)
# For another time, or only if something happens: the action would happen now.
_NOT_NOW = re.compile(
    r"\b(?:if|when(?:ever)?|unless|until|once|every|later|tomorrow|tonight|at\s+(?:\d|noon|midnight)|"
    r"(?:in|after)\s+(?:an?|\d+|" + _HOURS + r")\b)", re.I)


def lock_asked(prompt: str, action: str) -> bool:
    """Whether the person's message itself asks, as a request of its own, to lock this
    computer or put it to sleep now.

    Only the first line counts, without anything quoted or after a colon: what follows is
    often a pasted message or page. The earlier messages of the chat, and a "yes" to an offer,
    are not asking in this turn. Unclear is a no: the person can say it again plainly."""
    ask = _LOCK_ASK.get(action)
    lines = [line for line in (prompt or "")[:2_000].splitlines() if line.strip()]
    if ask is None or not lines:
        return False
    for sentence in re.split(r"[.!?;]+(?:\s|$)", _QUOTED.sub(" ", lines[0])):
        if _NOT_NOW.search(sentence):
            continue
        clauses = [sentence] if _TEXT_FOLLOWS.search(sentence) else re.split(
            r",|\b(?:and|then)\b", sentence, flags=re.I)
        if any(ask.match(clause.strip()) for clause in clauses):
            return True
    return False


def problem(tool, args: dict, prompt: str, *, previous_user: str = "", last_assistant: str = "",
            reply_before: str | None = None, forget_picked: dict | None = None) -> str | None:
    """Why this model-led call must not run, as a tool result, or None."""
    from service.router.model_led import effectful_call
    args = args if isinstance(args, dict) else {}
    if hostplatform.IS_LINUX and tool is not None and tool.name == "lock_or_sleep":
        from service.safety import policy
        action = policy.linux_lock_action(args)
        policy.note_lock_asked(action if lock_asked(prompt, action) else None)
        if lock_asked(prompt, action):
            return None
        return ("(lock_or_sleep was NOT run: the user's message does not ask for it. Nothing was changed; "
                "do not say it ran. If they seem to want it, tell them they can ask for it in a message of "
                "its own.)")
    if tool is None or not effectful_call(tool, args):
        return None
    name = tool.name
    said = f"{prompt} {previous_user}".strip()

    def stop(why: str, instead: str) -> str:
        return (f"({name} was NOT run: {why}. Nothing was changed or sent; do not say it ran. "
                f"{instead})")

    if (read_only_question(prompt) and not _asks_at_its_own_card(tool, args)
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
        # The loop offers forget only on this same rule (service/router/menu.forget_request);
        # asked again here, at the call, so no other way in can skip it. `reply_before` is
        # Harbor's reply right before this message, the only one a yes can answer.
        from service.router.menu import FORGET_NOT_ASKED, forget_query_problem, forget_request
        if forget_picked is not None:
            return None     # bound to the one id the person picked from forget's own list (the loop)
        named = forget_request(prompt, last_assistant if reply_before is None else reply_before)
        if named is None:
            return stop(FORGET_NOT_ASKED,
                        "Answer what they said, and tell them how to ask if they seem to want something forgotten.")
        query = str(args.get("query") or "")
        from service.utterance_shape import mask_quoted, quoted_spans
        # "all" in quoted words ('forget the note "all hands at 9"') names the fact, not its scope.
        reply = last_assistant if reply_before is None else reply_before
        # Whole words, so "really" in a quote never makes "all" look quoted. The message and the object
        # are checked with their quotes masked; only the model's query needs this.
        quoted = set(re.findall(r"\w+", " ".join(t[a:b] for t in (prompt, reply) for a, b in quoted_spans(t)).casefold()))
        broad = [m.group(0) for m in _BROAD_FORGET.finditer(query)
                 if not set(re.findall(r"\w+", m.group(0).casefold())) <= quoted]
        broad += [m.group(0) for t in (mask_quoted(named), mask_quoted(prompt)) for m in _BROAD_FORGET.finditer(t)]
        if broad:
            return stop("forget removes one fact at a time; it cannot forget a whole source, topic or everything",
                        "Tell the user Harbor can forget one fact at a time, and offer to forget specific "
                        "facts one by one (they can review memories with /memory).")
        if why := forget_query_problem(query, named, memories=_memories_with_all):
            return stop(why, f"Call forget again with the words that name the fact in {named!r}, leaving out "
                             "words like my, old or appointment and adding nothing, or ask which fact they mean.")
        return None         # asked for in so many words: the checks below are for other deletions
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


def _memories_with_all(words) -> list[str]:
    """The texts of the active memories that have every one of `words` as whole words: the rule
    forget itself deletes by (service/memory/facts.names_all_terms)."""
    from service.memory.facts import names_all_terms
    from service.tools.memory_tools import store
    query = " ".join(sorted(words))
    return [row["text"] for row in store.search(query, 1000) if names_all_terms(query, row["text"])]

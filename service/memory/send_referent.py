"""What "this" means in "send this to Trishy": Harbor's own previous answer.

2026-12-03 debug export: "what is up for tomorrow" -> a day plan; "send this to
trishe" -> "Trishy or the family group?"; "just Trishy" -> a send_message card
with the text "Thanks for the clarification! I'm sending this now." By the
third turn nothing told the model that "this" was the day plan two turns back,
so it wrote a filler line about the clarification instead.

The model does not get to guess. When the user points a send at Harbor's own
answer ("send this to X", "forward that to mom", "text Trishy this"), or answers
the clarification that followed one ("just Trishy"), the send's text is bound to
that answer, made readable as a text (markdown taken out, the closing "let me
know" offer dropped). The send still goes through policy and its always-shown
confirmation card, which now shows the real text.

Rules:
- Deterministic: built from the stored turns only, never by a model.
- Only Harbor's own answer: "this" is never bound to an answer that was itself
  offering or presenting a draft ("Want me to send it?", 'You could say: "..."');
  the model handles that draft.
- Only a pointer, never a new body: a request that says what to write or adds
  to it ("send this to mom: running late", "... with a note", "..., she'll love
  it", quotes, more than a dozen words) is left alone.
- The answer as it is: a request for another version of it ("... but leave
  out the essay", "... in Spanish", "... as a list") is left to the model.
- Short-lived: a clarification chain of at most MAX_CHAIN turns, and each
  link is a short reply naming a recipient to Harbor's own question about who
  or how to send. "no", "never mind", "what's the weather", "tell her hi" and
  any reply after Harbor reported the send end it. After an open "Who should I
  send it to?" the reply cannot be found in the question, so it is taken only
  when it is one of the user's saved contacts or a relation word ("mom"); a
  question that also asks about the content takes no such reply.
- Never a question: an answer that ends by asking something is not sent on.
"""
from __future__ import annotations

import re

MAX_CHAIN = 4             # user turns from the pointing request to now
_MIN_REFERENT = 40        # shorter answers are not worth sending as "this"
_MAX_REFERENT = 6000      # a longer one is left to the model
_MAX_POINTER_WORDS = 12
_MAX_SHORT_ANSWER_WORDS = 6

SEND_TOOLS = {"send_message": ("text",), "draft_message": ("text",),
              "send_email": ("body",), "draft_email": ("body",),
              "schedule_send": ("body", "text"), "send_chat": ("text",)}

_VERB = r"(?:send|text|forward|fwd|share|message|msg|email|e-mail|mail|pass|shoot|drop|imessage)"
_THING = (r"(?:this|that|these|those|the\s+above|all\s+(?:of\s+)?(?:this|that)|"
          r"(?:this|that|the|your)\s+(?:list|plan|schedule|summary|answer|reply|rundown|breakdown|recap|info|agenda)|"
          r"what\s+you\s+(?:just\s+)?(?:said|wrote|sent|told\s+me|gave\s+me))")
# "send this to Trishy", "can you forward that along to mom", "share this with dad",
# "send this" alone. The pointer must END or lead into a destination: in
# "text mom that I'm late" the "that" opens the message itself. What follows
# is a whole word, so in "send this tool to Sam" or "forward that onboarding
# email to Sam" the pointer names something else. A stretched or misspelt one
# ("pleaseee", "tooo", "tommorow") still leads on.
_POINTER_THEN_DEST = re.compile(
    rf"\b{_VERB}(?:\s+(?:it\s+)?(?:over|along|on))?\s+{_THING}"
    rf"(?:\s+(?:over|along|on))?(?=\s*(?:(?:to|with|over\s+to|via|by|through|on|pleas+e+)\b(?!-)"
    rf"|(?:too+|towards?|to-?(?:day|nig?h?t|m+o?r+o?w)|tonite|together|one|ones|only|once|onto|onwards?"
    rf"|within|without|throughout)\b|[.!?]|$))", re.I)
# A decline: "I'll pass on that", "pass on that.", "drop that", "let's drop
# this." The request is the whole prompt, or follows "I'll", "we'd", "let's"
# and the like, and nothing comes after the pointer but "one" or "please", so
# "pass on this to Robin", "pass this on" and "can you pass on this?" read as before.
_DECLINE = re.compile(
    r"(?:^(?:(?:ok(?:ay)?|nah|no|actually|then|maybe|hmm)\s+)?"
    r"|\b(?:(?:i|we)(?:['’]ll|['’]d|\s+will|\s+would)|i['’]m\s+(?:gonna|going\s+to)|let['’]?s)\s+)"
    rf"(?:just\s+)?(?:pass\s+on\s+(?:this|that|these|those)|drop\s+{_THING})"
    r"(?:\s+one)?(?:\s+to\s+be\s+honest)?(?:[\s,]+please)?\s*[.!]*$", re.I)
# "text Trishy this", "send mom the above": verb, one or two name words, pointer, end.
_DEST_THEN_POINTER = re.compile(
    rf"\b{_VERB}\s+(?!me\b)[\w'’.-]+(?:\s+[\w'’.-]+)?\s+{_THING}\s*[.!?]*\s*$", re.I)
# What comes right before a pointer that asks for no send: it is turned down
# ("don't send this to mom", "let's not ...", "never ...", "don't you dare ...",
# "I don't want to ...", "you shouldn't ...", "no need to ...") or asked about
# ("did you send that to Sam?", "who'd you send that to?", "didn't you ...",
# "should I send this to my boss?", "do you think I should ...", "not sure if
# I should ..."). Not "why don't you send this", "don't forget to send this",
# "never mind, send this", "I want to send this" or "do you think you could
# send this".
_NOT_ASKED = re.compile(
    r"(?:(?:(?<!\bwhy\s)\b(?:don['’]?t|do\s+not|shouldn['’]?t|should\s+not)|\bnever"
    r"|\b(?:let['’]?s|rather|better|maybe|probably)\s+not|\bnot\s+to|\bno\s+need\s+to"
    r"|\b(?:don['’]?t|do\s+not)\s+(?:you|u)\s+(?:(?:even|ever)\s+)?dare"
    r"|\b(?:don['’]?t|do\s+not|didn['’]?t|did\s+not)\s+(?:(?:really|even|actually)\s+)?"
    r"(?:(?:want|need|have|mean)\s+(?:(?:you|u)\s+)?to|wanna))"
    r"\s+(?:(?:ever|even|actually|yet)\s+)?"
    r"|\b(?:(?:did(?:n['’]?t|\s+not)?|(?:who|where|why|when|how|what)['’]d)\s+(?:you|u|we|i)"
    r"|should(?:n['’]?t)?\s+i|(?:think|if|whether)\s+i\s+should)"
    r"\s+(?:(?:already|ever|actually|just|really|also|even|not)\s+)?)$", re.I)
# The user says what to write, or adds to it: the model writes that message.
_OWN_BODY = re.compile(
    r"[:\"“”]|,\s*(?!please\b)\w|\b(?:saying|that\s+says|and\s+(?:say|tell|add|ask|write|mention|let))\b|"
    r"\bwith\s+(?:a|an|the|my|this|some)?\s*(?:note|message|subject|comment|line|caption|title|intro)\b", re.I)
# A second message the user dictates beside the pointer: "send this to Sam and
# text Robin I'm late", "Text mom that I'm late and send this to dad". A clause
# opens on a message verb, names someone (one word, "my sister", "Robin Park")
# and goes on with what to say as "I ..." or "we ...". Not "and text Robin
# too", "and text it to Robin" or "and text mom when we land".
_DICTATED = re.compile(
    r"(?:^|[.;!?]\s*|\b(?:and|then|also|plus)\s+)(?:(?:then|also|please)\s+)?"
    r"(?:text|message|msg|imessage|email|e-mail|mail|dm|tell|ask|remind)\s+"
    r"(?!(?:this|that|these|those|it|me|all|what)\b)"
    r"(?:(?:my|the|our)\s+(?:[\w'’-]+\s+)?)?(?!(?:to|with)\b)[\w'’-]+(?:\s+(?-i:[A-Z])[\w'’-]*)?"
    r"\s+(?:that\s+)?(?:i|i['’]m|im|i['’]ll|i['’]ve|i['’]d|we|we['’]re|we['’]ll)\b", re.I)
# A short reply that is not a recipient: it declines, moves on, or dictates.
_NOT_A_RECIPIENT = re.compile(
    r"\b(?:no|nope|nah|cancel|stop|don['’]?t|do\s+not|never\s*mind|nvm|forget|actually|instead|"
    r"thanks|thank\s+you|wait|hold|later|what|how|why|when|where|tell|say|ask|write|mention|let)\b", re.I)
# A reply that names a recipient: "just Trishy", "Robin Park", "the family
# group", "text", an address or a number. Its words must be ones Harbor's own
# question offered, and every one a name (capitalised there), a group word or a
# number, so "just the meetings", "keep it short", "only the AM items" and
# "Monday" are answers about the message, not a person.
_LEAD = re.compile(r"^(?:(?:just|only|to|the|my|our|send\s+(?:it\s+)?to)\s+)+", re.I)
_CHANNEL = r"(?:text|texts|message|messages|imessage|sms|email|e-mail|mail)"
_GROUP_WORDS = {"group", "family", "chat", "of", "the"}
_NOT_NAMES = {
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    "january", "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december", "am", "pm", "today", "tomorrow", "tonight",
    "morning", "afternoon", "evening", "full", "short", "all", "both", "none", "everything"}
# An open question about who gets it ("Who should I send it to?", "Who's it
# for?", "Which contact?"): the reply's name cannot be in the question, so it is
# accepted when it reads as a name and nothing else.
_WHO_QUESTION = re.compile(
    r"\bwho(?:m)?\b(?:(?!\?).){0,60}\b(?:send|text|message|email|e-mail|forward|share|go|to|for)\b"
    r"|\bwho(?:['’]s|\s+is)\s+(?:it|this|that)\s+for\b"
    r"|\bwhich\s+(?:contact|person|recipient)\b"
    r"|\b(?:send|text|message|email|forward|share)\s+(?:it|this|that)\s+to\s+who(?:m)?\b", re.I)
# Where a sentence of Harbor's reply ends; a title ("Dr. Lee") ends none.
_SENTENCE_END = re.compile(r"(?<=[.!?])(?<!\bDr\.)(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bSt\.)"
                           r"(?<!\bJr\.)(?<!\bSr\.)(?<!\bMt\.)(?<!\bProf\.)\s+|\n")
# Words a person's name can be, lower case or not.
_RELATIONS = {"mom", "mum", "mother", "dad", "father", "mama", "papa", "sister", "brother", "sis",
              "bro", "wife", "husband", "partner", "grandma", "grandpa", "nana", "aunt", "uncle",
              "cousin", "boss", "roommate", "son", "daughter"}
_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\+?[\d(][\d ()./-]{6,}\d")
# Harbor already reported the send's outcome: the chain is over.
_SEND_OUTCOME = re.compile(r"\b(?:sent|didn['’]?t\s+send|did\s+not\s+send|not\s+sent|scheduled|cancel(?:l)?ed)\b", re.I)
# A "sent" or "scheduled" that only offers the send, inside a closing question
# put as one: "Should this be sent to Robin or the family group?", "Do you want
# it sent to Sam?", "Who would you like this sent to?", "... or sent now?". A
# send told in any other order ("It was sent to Robin, anyone else?", "I have it
# scheduled for 9, who else?") is still an outcome.
_QUESTION_OPENS = re.compile(r"[\s*_]*(?:should|shall|would|could|can|do|did|who|whom)\b", re.I)
_OFFERED = re.compile(
    r"\b(?:should|shall|would|could|can)\s+(?:it|this|that|these|those|they|(?:the|your)\s+\w+)"
    r"\s+be\s+(?:sent|scheduled)\b"
    r"|\byou\s+(?:want|like)\s+(?:it|this|that|these|those|them)\s+(?:sent|scheduled)\b", re.I)
_OFFERED_ALTERNATIVE = re.compile(r"\bor\s+(?:sent|scheduled)\b", re.I)

# Harbor's answer that offers a draft of its own ("Want me to send it?").
_DRAFT_OFFER = re.compile(
    r"\b(?:want\s+me\s+to|should\s+i|shall\s+i|would\s+you\s+like\s+me\s+to|ready\s+to\s+send|"
    r"here(?:'s|’s|\s+is)\s+(?:a|the|your)\s+draft)\b[^?]*\b(?:send|text|email|draft)\b", re.I)
# The host's own stored note for a reply that ended on a draft card
# (service/main._draft_turn_note): 'Drafted a text to Mom for you to review:
# "..." This reply sent nothing; the draft card's Send button sends it.'
_DRAFT_NOTE = re.compile(r"^\s*Drafted a text to .{1,200}? for you to review:"
                         r"|\bThis reply sent nothing; the draft card's Send button sends it\.\s*$")
# The same "Here's a draft text for Sam" in the first line of a draft too long
# for its lead to fall in the last 400 characters.
_DRAFT_TITLE = re.compile(
    r"\bhere(?:'s|’s|\s+is)\s+(?:a|the|your)\s+draft\b[^?\n]*\b(?:send|text|email|draft)\b", re.I)
# The user asked Harbor for a message to send: "what should I text Robin to
# say I'm late?", "how should I reply to Sam?", "help me write a text to Robin".
# Not "what do I say to Siri", "what should I write in my cover letter" or
# "what should I send Robin for her birthday": that answer is shared as it is.
_ASKS_FOR_WORDS = re.compile(
    r"\bwhat\s+(?:should|could|would|shall)\s+i\s+(?:text|message|email|reply|respond)\b"
    r"|\bhow\s+(?:should|would|shall)\s+i\s+(?:reply|respond)\b"
    r"|\b(?:write|draft|compose)\s+(?:me\s+)?(?:a|an)\s+(?:\w+\s+)?(?:text|message|reply|email)\b", re.I)
# ...and Harbor's answer opens by handing that message over, with no closing
# offer: 'You could say: "..."', "Sure! Here's a message you could send Robin:"
# and the message below, "Here's a text for Robin:", "Here's what you could say
# to Robin:", "How about this:", "Here you go:", "Try something like:", "Here's
# a quick one:", 'Something like this works:' and nothing but the quoted
# message. The lead ends its line with a colon or with one quoted span, so "You
# can text "READY" to 55501 to confirm", "You could try leaving by 8:15", "How
# about this: you text her after 5" and "Here's the latest message from Robin:"
# stay answers.
_HANDS_OVER = re.compile(
    r"[\s*_]*(?:[^\s.!?:,]+(?:[ \t]+[^\s.!?:,]+){0,2}[.!,]\s+)?(?:"
    r"(?:you\s+(?:could|can|might)\s+(?:say|write|send|text)(?:\s+something\s+like)?"
    r"(?:\s+(?:her|him|them|(?-i:[A-Z])[\w'’-]*))?"
    r"|here(?:'s|’s|\s+is)\s+(?:a|an|one)\s+(?:\w+\s+){0,2}?(?:message|text|reply|email|note)"
    r"\s+you\s+(?:could|can|might)\s+send(?:\s+to)?(?:\s+(?:her|him|them|(?-i:[A-Z])[\w'’-]*))?"
    r"|here(?:'s|’s|\s+is)\s+(?:a|an|one|your)\s+(?:\w+\s+){0,2}?(?:message|text|reply|email)"
    r"\s+for\s+(?:her|him|them|(?-i:[A-Z])[\w'’-]*(?:\s+(?-i:[A-Z])[\w'’-]*)?)"
    r"|here(?:'s|’s|\s+is)\s+what\s+you\s+(?:could|can|might)\s+(?:say|write|send|text)"
    r"(?:\s+to)?(?:\s+(?:her|him|them|(?-i:[A-Z])[\w'’-]*(?:\s+(?-i:[A-Z])[\w'’-]*)?))?"
    r"|here(?:'s|’s|\s+is)\s+(?:a|one)\s+(?:quick|short)\s+one|here\s+you\s+go"
    r"|how\s+about(?:\s+something\s+like)?\s+this|try\s+(?:something\s+like|saying)(?:\s+this)?)"
    r"[*_]*(?:[ \t]*:[*_]*[ \t]*\n|[ \t]*:?[*_]*[ \t]*[\"“][^\"“”\n]{8,}[\"”][.!]?[ \t]*(?:\n|$))"
    r"|something\s+like(?:\s+this)?(?:\s+(?:works|would\s+work|could\s+work|might\s+work))?[*_]*"
    r"[ \t]*:\s*[\"“][^\"“”]{8,}[\"”][.!]?\s*$)", re.I)
# Harbor's answer opens by reporting what it just did: "Done, I sent your text
# to Robin: ...", "Message sent to Robin Park ...", "Reminder set: ...",
# "Okay, I've set a reminder ...". That sentence is no message to pass on; the
# model finds the one meant. Not "Robin sent you the slides", "Done! Here's your
# plan", "Scheduled for tomorrow:" or "I've created a study plan for you".
_REPORTS_ACTION = re.compile(
    r"(?:(?:done|all\s+set|ok(?:ay)?|sure|great|alright|got\s+it|perfect|no\s+problem|of\s+course)"
    r"\s*[.!,—–-]+\s*)?"
    r"(?:sent\s*[.!,—–-]|sent\s+(?:it|them|your|the)\b|sent\s+to\s+(?!you\b)"
    r"|(?:message|text|email|e-mail|reply)\s+(?:sent|scheduled)\s+to\s+(?!you\b)"
    r"|scheduled\s*:\s*(?:email|text)\s+to\b|scheduled\s*[.!]"
    r"|reminder\s+(?:set|updated|added|created)\b"
    r"|added\s+[\"“][^\"”]{1,80}[\"”]\s+to\s+your\s+(?:calendar|reminders)\b"
    r"|handed\s+to\s+\w+\s+for\b"
    r"|i(?:['’]ve|\s+have)?\s+(?:just\s+|now\s+|also\s+|(?:went|gone)\s+ahead\s+and\s+)?"
    r"(?:(?:sent|texted|emailed|e-mailed|messaged|forwarded|replied)\b"
    r"|scheduled\s+(?:it\b|(?:(?:your|the|a|an)\s+)?(?:text|message|email|reply|send|reminder)\b)"
    r"|(?:set|added|created)\s+(?:a|an|the|your)\s+(?:\w+\s+){0,2}?(?:reminder|alarm|timer|event)\b"
    r"|added\s+.{1,80}?\s+to\s+your\s+(?:calendar|reminders)\b))", re.I)
# The user asks for a changed version: the model writes it. Another language
# ("... in Spanish", not "in Spanish class"), a shorter or reworded text ("...
# but shorter", "... translated"; not "to Robin to translate").
_REWORDED = re.compile(
    r"\bin\s+(?:spanish|french|german|italian|portuguese|chinese|mandarin|cantonese|japanese|korean|hindi|"
    r"arabic|russian|vietnamese|tagalog|dutch|polish|turkish|hebrew|greek|ukrainian|thai|urdu|bengali|"
    r"punjabi|tamil|telugu|farsi|persian|swahili)\b(?=\s*(?:\b(?:to|please|too|instead)\b|[.!?]|$))"
    r"|\bbut\s+(?:summari[sz]e|translate|shorten|condense|reword|rephrase|simplify)\b"
    r"|\b(?:shorter|shortened|summari[sz]ed|translated|condensed|reworded|rephrased|simplified)\b", re.I)
# A list made of an answer that is not one: "... as a list", "... as bullet points".
_AS_LIST = re.compile(r"\b(?:as|in)\s+(?:a\s+)?(?:(?:bullet(?:ed)?|numbered)\s+)?(?:list|bullets|bullet\s+points)\b",
                      re.I)
_LIST_LINE = re.compile(r"^\s*(?:-|\d+[.)])\s", re.M)
# Part of the answer left out or picked out: "... but leave out the essay",
# "... without the dinner part", "... but only the morning part". What follows
# "the" must name part of the answer: "part", "line", "first"..., or words that
# are all in it ("the problem set"). "Everyone except the kids", "the group but
# only the adults", "skip the group chat" and "without the formatting" are not.
_PART_OF = re.compile(
    r"\b(?:leav(?:e|ing)\s+(?:out|off)|(?:tak(?:e|ing)|cut(?:ting)?)\s+out|without|minus|excluding|"
    r"except(?:\s+for)?|skip(?:ping)?|but\s+(?:only|just))\s+(?:the|that|those|these)\s+"
    r"((?:(?!(?:to|and|but|or|please|in|on|via|with|from)\b)[A-Za-z][\w'’-]*\s*){1,3})"
    r"|\bleav(?:e|ing)\s+(?:the|that|those|these)\s+((?:[A-Za-z][\w'’-]*\s+){1,3}?)out\b", re.I)
_PART_WORDS = {"part", "parts", "bit", "bits", "section", "sections", "line", "lines", "item", "items",
               "paragraph", "paragraphs", "sentence", "sentences", "bullet", "bullets", "point", "points",
               "stuff", "rest", "end", "beginning", "intro", "details", "highlights", "gist", "times",
               "first", "last", "second", "third", "final", "top", "bottom", "middle",
               "morning", "afternoon", "evening"}
_NOT_PART = {"one", "ones", "two", "three", "her", "his", "him", "our", "your", "their", "them", "all", "any",
             "other", "others", "thing", "things", "new", "old", "kids", "children", "parents", "guys", "girls",
             "boys", "adults", "family", "group", "team", "everyone"}
# Closing lines that speak to the user, not to whoever gets the message.
_CLOSING_OFFER = re.compile(
    r"^\s*(?:i\s+hope\b|let\s+me\s+know\b|would\s+you\s+like\b|want\s+me\s+to\b|"
    r"do\s+you\s+want\s+me\b|if\s+you(?:'d|’d|\s+would)\s+like\b|feel\s+free\b|"
    r"is\s+there\s+anything\b|anything\s+else\b)", re.I)


def points_at_answer(prompt: str) -> bool:
    """True when the prompt sends "this" (Harbor's answer) somewhere."""
    text = (prompt or "").strip()
    if (not text or _OWN_BODY.search(text) or _DICTATED.search(text)
            or len(text.split()) > _MAX_POINTER_WORDS):
        return False
    # A decline after a send request ("Send this to Sam. I'll pass on that.")
    # turns down something else, so the send stands.
    decline = _DECLINE.search(text)
    if decline and not points_at_answer(text[:decline.start()]):
        return False
    # One pointer that is not turned down or asked about is enough: "don't
    # send this to mom. send this to dad".
    return any(not _NOT_ASKED.search(text[:m.start()])
               for pointer in (_POINTER_THEN_DEST, _DEST_THEN_POINTER) for m in pointer.finditer(text))


def _short_answer(prompt: str) -> bool:
    """A reply that can only be naming who (or how) to send to."""
    text = (prompt or "").strip()
    return (bool(text) and "?" not in text and len(text.split()) <= _MAX_SHORT_ANSWER_WORDS
            and not _OWN_BODY.search(text) and not _NOT_A_RECIPIENT.search(text))


def _asks(reply: str) -> bool:
    """Harbor's reply ends by asking something, with no send outcome reported."""
    reply = reply or ""
    end = reply.rfind("?")
    if not (end >= len(reply) - 300 and end >= 0):
        return False
    # Every send word must sit in the final question (after the last sentence
    # end before its "?"), and only offer the send there.
    start = max(reply.rfind(c, 0, end) for c in ".!?\n") + 1
    question = reply[start:end]
    offers = ([m.span() for m in _OFFERED.finditer(question)]
              if _QUESTION_OPENS.match(question) else [])
    if offers:
        offers += [m.span() for m in _OFFERED_ALTERNATIVE.finditer(question)]
    return all(any(a <= m.start() - start and m.end() - start <= b for a, b in offers)
               for m in _SEND_OUTCOME.finditer(reply))


def _names_recipient(prompt: str, question: str) -> bool:
    """The short reply is one of the recipients Harbor's question offered."""
    text = re.sub(r"[\s,]+please$", "", (prompt or "").strip().rstrip(".!"), flags=re.I).strip()
    if not _short_answer(text) or not _asks(question):
        return False
    if _ADDRESS.fullmatch(text):
        return True
    core = _LEAD.sub("", text).strip()
    asked = re.sub(r"[*_`]", "", question)
    if re.fullmatch(_CHANNEL, core, re.I):
        return bool(re.search(rf"\b{_CHANNEL}\b", asked, re.I))
    found = re.search(rf"(?<![\w]){re.escape(core)}(?![\w])", asked, re.I) if core else None
    # "Should I add the Standup too?" -> "Standup" is about the message. A
    # sentence about it before the closing question ("I'll keep the bullet
    # points as they are. Trishy or the family group?") leaves the names that
    # question offers as recipients: one of an "or" choice, or the one it is
    # sent "to" or "for". "I'll leave out the dentist. Standup too?", "...
    # Should the Retro go in, or not?" and "... Should I change it to Spanish?"
    # offer none.
    about_content = re.compile(r"\b(?:add|include|keep|drop|leave|remove|mention|put|skip|cut)\b", re.I)
    if found and about_content.search(asked) and not _WHO_QUESTION.search(asked):
        last = _SENTENCE_END.split(asked[:asked.rfind("?")])[-1]
        det, name = r"(?:(?:the|my|our|your)\s+)?", rf"{re.escape(core)}(?![\w])"
        item = rf"{det}[\w'’.-]+(?:\s+[\w'’.-]+)?"
        sent = r"\b(?:send|sent|text|message|email|e-mail|forward|share|go|goes|going)\b.*?"
        offered = re.compile(rf"\bor\s+(?:(?:to|for)\s+)?{det}{name}|{sent}\b(?:to|for)\s+{det}{name}"
                             rf"|(?<![\w]){name}(?:\s*,\s*{item})*\s*,?\s+or\b", re.I)
        found = None if about_content.search(last) else offered.search(last)
        found = found and re.search(rf"(?<![\w]){name}", found.group(), re.I)
    if found:
        words = re.findall(r"[\w'’.-]+", found.group())
        if (not any(w.lower() in _NOT_NAMES for w in words)
                and all(w[0].isupper() or w[0].isdigit() or w.lower() in _GROUP_WORDS
                        or w.lower() in _RELATIONS for w in words)
                and any(w[0].isupper() or w.lower() == "group" or w.lower() in _RELATIONS
                        for w in words)):
            return True
    return _open_who_answer(core, asked)


def _open_who_answer(core: str, asked: str) -> bool:
    """A recipient given to an open "who should get it?" question that offered
    none: a relation word on its own ("mom", "my sister") or one of the user's
    saved contacts, matched on whole words. Anything else ("not now", "open
    Safari", "add lunch", "hi mom") is not a recipient."""
    # Only the final question, and only when it asks about nothing else.
    last = re.split(r"(?<=[.!?\n])\s+", asked.strip().rstrip("?").strip())[-1]
    if not _WHO_QUESTION.search(last + "?") or re.search(r"\b(?:and|also|or)\b", last, re.I):
        return False
    words = core.split()
    if not 1 <= len(words) <= 3 or not all(re.fullmatch(r"[A-Za-z][A-Za-z'’.-]*", w) for w in words):
        return False
    if len(words) == 1 and words[0].lower() in _RELATIONS:
        return True
    return _is_saved_contact(core)


def _is_saved_contact(name: str) -> bool:
    try:
        from service.tools import imessage_tools
        found = imessage_tools.find_contacts(name)
        aliases = imessage_tools._contact_aliases  # nickname, organization, ...
    except Exception:  # noqa: BLE001 - no contacts: not a recipient we can vouch for
        return False
    whole = re.compile(rf"(?<![\w]){re.escape(name.strip())}(?![\w])", re.I)
    return any(whole.search(n) for c in found
               for n in [str(c.get("name") or ""), *aliases.get(str(c.get("name") or "").lower(), [])])


def for_text(answer: str) -> str:
    """Harbor's markdown answer as something readable in Messages or Mail."""
    lines = []
    for line in (answer or "").replace("\r\n", "\n").split("\n"):
        line = re.sub(r"^\s{0,3}#{1,6}\s*", "", line)            # headings
        line = re.sub(r"^(\s*)[*+-]\s+", r"\1- ", line)           # bullets
        line = re.sub(r"(\*\*|__)(.+?)\1", r"\2", line)           # bold
        line = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", line)  # italics
        line = re.sub(r"`([^`]*)`", r"\1", line)
        lines.append(line.rstrip())
    paragraphs = [p.strip("\n") for p in re.split(r"\n\s*\n", "\n".join(lines)) if p.strip()]
    while len(paragraphs) > 1 and _CLOSING_OFFER.match(paragraphs[-1]):
        paragraphs.pop()
    return "\n\n".join(paragraphs).strip()


def _stem(word: str) -> str:
    word = word.lower()
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _changes_answer(prompt: str, text: str) -> bool:
    """The request asks for another version of the answer `text` (part of it,
    another language, a list), which the model writes, not the answer as is."""
    if _REWORDED.search(prompt or ""):
        return True
    if _AS_LIST.search(prompt or "") and len(_LIST_LINE.findall(text)) < 2:
        return True
    words = {_stem(w) for w in re.findall(r"[A-Za-z][\w'’-]*", text)}
    for m in _PART_OF.finditer(prompt or ""):
        named = [w.lower() for w in re.findall(r"[A-Za-z][\w'’-]*", m.group(1) or m.group(2))]
        own = [w for w in named if len(w) > 2 and w not in _NOT_PART]
        if any(w in _PART_WORDS for w in named) or (own and all(_stem(w) in words for w in own)):
            return True
    return False


def referent(exchanges: list[tuple[str, str]], prompt: str) -> str | None:
    """The answer "this" points at for the current prompt, ready to send, or None.

    exchanges: the session's completed (user, assistant) pairs, oldest first,
    not including the current prompt. A turn is in the send chain when it
    points at an answer, or when it is a short reply to Harbor's question
    about a turn that was ("Trishy or the family group?" -> "just Trishy").
    The referent is Harbor's answer just before the chain began.
    """
    exchanges = [(str(u or ""), str(a or "")) for u, a in exchanges][-(MAX_CHAIN + 1):]
    chain = []
    for i, (user, _) in enumerate(exchanges):
        prev = chain[-1] if chain else False
        reply_before = exchanges[i - 1][1] if i else ""
        chain.append(points_at_answer(user) or (prev and _names_recipient(user, reply_before)))
    last_reply = exchanges[-1][1] if exchanges else ""
    now = points_at_answer(prompt) or (bool(chain) and chain[-1]
                                        and _names_recipient(prompt, last_reply))
    if not now:
        return None
    start = len(exchanges)
    while start > 0 and chain[start - 1]:
        start -= 1
    if start == 0 or len(exchanges) - start + 1 > MAX_CHAIN:
        return None
    asked, answer = exchanges[start - 1]
    if (_DRAFT_OFFER.search(answer[-400:]) or _DRAFT_TITLE.search(answer.lstrip().split("\n", 1)[0])
            or _DRAFT_NOTE.search(answer)
            or (_ASKS_FOR_WORDS.search(asked) and _HANDS_OVER.match(answer))):
        return None
    text = for_text(answer)
    if text.endswith("?"):
        return None  # Harbor's own question is not something to send on
    if _REPORTS_ACTION.match(text[:160]):
        return None  # "Done, I sent your text to Robin": a receipt, not a message
    if any(_changes_answer(user, text) for user in [u for u, _ in exchanges[start:]] + [prompt]):
        return None  # "... but leave out the essay": the model writes that version
    return text if _MIN_REFERENT <= len(text) <= _MAX_REFERENT else None


def bindings(text: str) -> dict[str, dict]:
    """run_agent tool_argument_bindings that make every send carry `text`."""
    return {tool: {field: text for field in fields} for tool, fields in SEND_TOOLS.items()}


def system_message() -> dict:
    return {"role": "system", "content": (
        "The user wants to send your earlier answer (\"this\") to someone. Harbor fills in that "
        "answer as the message text itself, so do not write a new message or a note about the "
        "request. Work out only the recipient (ask one short question if it is unclear), then "
        "call the send tool; the user confirms the text on a card.")}

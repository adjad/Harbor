"""Announcements: mail written to many people that asks nothing of the user.

A professor's "Announcement: class is canceled", a club's "Reminder: meeting
Thursday", a Canvas or Ed notification, a department newsletter from a person's
address. Such mail can be something to read, but it is never waiting for an
answer and never gets a drafted reply. The exception is mail that asks the user
personally for something: their name, a direct question to "you", or a task with
a deadline ("submit your form by Friday", "HW 4 is due Friday"). That is a to-do,
not a reply.

Pure rules, no model. Two parts:
  is_broadcast_mail(item): the mail went to a crowd (see the signs below);
  asks_me(item): the newest incoming words ask the user, not everyone.
announcement(item) is the first and not the second. One-to-one mail, which has
none of the signs, is never touched: a person asking a question stays a reply.
"""
from __future__ import annotations

import re

_FROM_HEADER = re.compile(r"^From (?P<who>.+?) · [^\n]*:\n", re.M)
_ADDRESS = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")

# Subject: a label an announcement carries.
_SUBJECT = re.compile(
    r"^\s*(?:(?:re|fwd?):\s*)*(?:\[[^\]]{1,30}\]\s*)?(?:announcements?|reminders?|notices?|newsletter|"
    r"important notice|class (?:is )?(?:cancel+ed|moved|canceled)|"
    r"no class|office hours (?:moved|cancel+ed|changed|update)|schedule change)\b"
    r"|\b(?:newsletter|weekly (?:update|digest|roundup)|class cancel+ed|no class|office hours (?:moved|cancel+ed|"
    r"changed)|you(?:'|’)re invited|save the date|new announcement|announcement)\b", re.I)

# Body: addressed to a crowd, or a notification about an announcement.
_CROWD_SALUTATION = re.compile(
    r"^\W*(?:(?:hi|hello|hey|dear|good (?:morning|afternoon|evening)|greetings)[,\s]+)?(?:to )?"
    r"(?:all|everyone|everybody|folks|friends|team|class|students|members|colleagues|classmates|campers|"
    r"residents|participants|attendees|undergrads|undergraduates|grad students|parents|families|"
    r"(?:cs|math|bio|chem|physics|econ|stat)\w*\s*\d*\s+(?:students|class))\b", re.I | re.M)
_BODY_ANNOUNCE = re.compile(
    r"\b(?:posted a new announcement|new announcement|this is a reminder|just a reminder|quick reminder|"
    r"friendly reminder|reminder that|i(?:'|’)?m writing to (?:let you know|announce|remind)|"
    r"we (?:are|re) (?:pleased|excited|happy|thrilled) to (?:announce|invite)|please join us|all are welcome|"
    r"everyone is (?:welcome|invited)|open to all|you(?:'|’)re (?:all )?invited|class (?:is|will be) "
    r"(?:cancel+ed|moved|held)|no class|office hours (?:are |have been |will be )?(?:moved|cancel+ed|changed)|"
    r"announcements?|newsletter|this week(?:'|’)s (?:update|news)|for your information)\b", re.I)

# What asks the user personally.
_DIRECT_QUESTION = re.compile(
    r"[^.?!\n]*\b(?:can|could|would|will|did|do|are|have|should|may) you\b[^?\n]*\?|"
    r"[^.?!\n]*\byou\b[^?\n]*\?|[^.?!\n]*\byour\b[^?\n]*\?", re.I)
_TASK_WITH_DEADLINE = re.compile(
    r"\b(?:please\s+)?(?:submit|send|turn in|hand in|upload|return|complete|fill (?:out|in)|sign|register|rsvp|"
    r"reply|respond|confirm|bring|email me|let me know|get back to me)\b[^.\n]{0,80}\b(?:by|before|no later than|until)\b"
    r"|\b(?:you|your)\b[^.\n]{0,60}\b(?:must|need to|have to|are required to|should)\b[^.\n]{0,60}"
    r"\b(?:by|before|no later than)\b"
    r"|\b(?:i|we) need (?:you|your)\b|\bplease (?:reply|respond|confirm|let me know|get back to me)\b"
    r"|\b(?:can|could|would|will) you (?:please )?\w+", re.I)
_SALUTATION_NAME = re.compile(r"^\W*(?:hi|hello|hey|dear)\b[,\s]+(?P<name>[A-Za-z][\w'-]+)", re.I)
# A deadline stated to everyone, which is the user's too: "problem set 4 is due Friday",
# "HW4 due Fri Oct 30 11:59 PM", "final projects must be submitted by Friday", "the deadline
# to register is Oct 30". Not "due to", "due back", "was due", nor a time with no day or clock.
# Only real day and month names: "monthly", "Sunset" and "friendly" are not days.
_WHEN = (r"(?:(?:on|by|at|before|no later than|this|next|the|end of)\s+){0,2}"
         r"(?:(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)s?\b|"
         r"(?:mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\b|today\b|tonight\b|tomorrow\b|tmrw\b|noon\b|midnight\b|eod\b|"
         r"week\b|weekend\b|(?:january|february|march|april|may|june|july|august|september|october|november|"
         r"december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b\.?\s+\d|\d)")
_DEADLINE_STATED = re.compile(
    r"(?:(?<!\bwas )(?<!\bwere )\bdue:?|\bbe\s+(?:submitted|turned in|handed in|uploaded)\b"
    r"[^.!?\n]{0,40}?\b(?:by|before|no later than)|\b(?:deadline|due date)\b[^.!?\n]{0,40}?(?:\bis\b|:))\s+" + _WHEN,
    re.I)
# Earlier in the same clause: nothing is due ("no homework due this week"), or an arrival
# ("the bus is due at 8").
_NOT_A_DEADLINE = re.compile(r"\b(?:no|not|nothing|never)\b(?!\s+forget)|n['’]t\b(?!\s+forget)|"
                             r"\b(?:bus|shuttle|train|flight|speaker|guests?)\b", re.I)


def _states_deadline(body: str) -> bool:
    after = 0
    for match in _DEADLINE_STATED.finditer(body):
        clause = max([after] + [body.rfind(mark, 0, match.start()) + 1 for mark in ".!?\n"])
        if not _NOT_A_DEADLINE.search(body[clause:match.start()]):
            return True
        after = match.end()
    return False


def _newest_incoming(item: dict) -> str:
    """The words of the newest message not written by the user."""
    text = str(item.get("text") or "")
    parts = _FROM_HEADER.split(text)
    # split with a named group yields [head, who, body, who, body, ...]
    if len(parts) < 3:
        return text.partition("\n")[2] if text.startswith("Subject:") else text
    pairs = list(zip(parts[1::2], parts[2::2]))
    for who, body in reversed(pairs):
        if not who.startswith("You (the user)"):
            return body
    return pairs[-1][1]


def _subject(item: dict) -> str:
    return str(item.get("title") or "")


def recipient_count(item: dict) -> int | None:
    header = str(item.get("to_header") or "")
    if not header.strip():
        return None
    if re.search(r"undisclosed[- ]recipients|\bbcc\b", header, re.I):
        return 99
    return len(set(a.casefold() for a in _ADDRESS.findall(header)))


def is_broadcast_mail(item: dict) -> bool:
    """Signs the mail went to a crowd: undisclosed or many recipients, an
    announcement label on the subject, a "Dear students" salutation, a
    notification's own wording."""
    if item.get("source") != "mail" or item.get("digest") or item.get("critical"):
        return False
    count = recipient_count(item)
    if count is not None and (count >= 99 or count >= 5):
        return True
    body = _newest_incoming(item)
    if _SUBJECT.search(_subject(item)):
        return True
    opening = body.strip()[:200]
    if _CROWD_SALUTATION.search(opening):
        return True
    return bool(_BODY_ANNOUNCE.search(body[:1500]))


# First names that are also everyday words ("class will be canceled", "you may", "Mark your
# calendars", "Don't forget"): for these only the name's own uses count.
_WORD_NAMES = frozenset({
    "will", "may", "mark", "hope", "grace", "joy", "faith", "bill", "rose", "frank", "max", "miles", "guy", "chase",
    "drew", "pat", "sue", "don", "ray", "art", "page", "rich", "dawn", "summer", "autumn", "winter", "rain",
    "major", "honor", "charity", "patience", "penny", "lane", "star", "sky", "june", "april", "august", "river"})
# Right before a name: a greeting or thanks ("Hi will,", "Thanks, Will").
_GREETED = re.compile(r"(?:\b(?:hi|hey|hello|dear|thanks|thank you|thx|ty|cc)\W{0,3}|@)$", re.I)
# Right after a capitalised word that opens a sentence, the everyday word's own company:
# "Will everyone…", "May I…", "Mark your calendars", "Hope to see you", "Max 20 per team".
# Not a pronoun's contraction: "Mark you're up first" is said to Mark. A possessive still is the
# word's own company: "Will everyone's slides be ready?", "Mark someone's name". Any other
# contraction is not: "Will everyone'll be there?" is said to Will.
_ORDINARY_AFTER = re.compile(r"\s+(?:(?:you|your|we|i|all|there|the|this|that|these|those|"
                             r"they|he|she|it|our|my|us|to)\b(?!['’])|"
                             r"(?:everyone|everybody|someone|somebody|anyone|anybody|nobody)\b"
                             r"(?!['’](?:ll|re|ve|d|m)\b))"
                             r"|\s*\d", re.I)
# A word that takes a whole clause, contraction and all: "Hope you're well", "Hope everyone's rested",
# "Hope that's helpful", "Hope someone'll be there".
_TAKES_A_CLAUSE = frozenset({"hope"})
_CLAUSE_AFTER = re.compile(r"\s+(?:you|we|i|everyone|everybody|someone|somebody|anyone|anybody|nobody|"
                           r"all|they|he|she|it|there|this|that)['’]\w", re.I)
# Names that are also a month or a season, read as a date: "on May 12", "in June", "by the end
# of April", "mid-August", "this Summer", "Summer 2027".
_DATE_NAMES = frozenset({"may", "june", "april", "august", "summer", "autumn", "winter"})
_DATE_BEFORE = re.compile(r"(?:\b(?:in|on|by|of|until|till|through|since|from|this|next|last|early|late|during)\s+"
                          r"|\bmid-?\s*)$", re.I)


def _named(body: str, name: str) -> bool:
    pattern = rf"(?<![\w]){re.escape(name)}\b"
    word = name.casefold()
    if word not in _WORD_NAMES:
        return bool(re.search(pattern, body, re.I))
    for match in re.finditer(pattern, body, re.I):
        before, after = body[:match.start()], body[match.end():]
        if re.match(r"['’]t\b", after):
            continue                     # "Don't"
        if _GREETED.search(before) or (re.search(r",\s*$", before) and re.match(r"\s*(?:[.!?]|$)", after)):
            return True                  # "hi will,", "Thanks Mark", "sounds good, will!"
        if word in _DATE_NAMES and (_DATE_BEFORE.search(before) or re.match(r"\s*\d", after)):
            continue                     # "the final is on May 12", "in June", "Summer 2027"
        if not match.group(0)[:1].isupper():
            continue                     # "class will be canceled", "you may", "the passing mark is 60%"
        if re.match(r"\s*,|['’]s\b|\s+(?:is|was|are|has|had|and|said|says|will|would|can|could)\b", after):
            return True                  # "May, can you…", "Will's notes", "Mark will present"
        opening = _CROWD_SALUTATION.match(before)     # "Hello everyone, Will everyone…"
        opens = re.search(r"(?:^|[.!?\n])\s*$", before) or (opening and not before[opening.end():].strip(" ,:!"))
        if opens and (
                _ORDINARY_AFTER.match(after) or (word in _TAKES_A_CLAUSE and _CLAUSE_AFTER.match(after))):
            continue                     # "Will everyone…", "Mark your calendars", "Hope you're well"
        return True
    return False


def names_me(item: dict, names: list[str] | None = None) -> bool:
    """The newest incoming words name the user (a crowd's salutation never does)."""
    body = _newest_incoming(item)
    if names is None:
        from service.proactive import triage
        names = triage.user_names()
    return any(_named(body, n) for n in names if n and " " not in n)


def to_crowd_unnamed(item: dict, names: list[str] | None = None) -> bool:
    """Mail to a crowd that does not name the user: never waiting on their reply,
    even when it asks everyone something ("questions? let me know")."""
    return is_broadcast_mail(item) and not names_me(item, names)


def asks_me(item: dict, names: list[str] | None = None, deadlines: bool = True) -> bool:
    """The newest incoming words ask the user personally: by name (past the
    salutation of a crowd), a direct question, or a task with a deadline. With
    deadlines=False a deadline stated to everyone does not count."""
    body = _newest_incoming(item)
    if names is None:
        from service.proactive import triage
        names = triage.user_names()
    if names_me(item, names):
        return True
    if _DIRECT_QUESTION.search(body):
        return True
    return bool(_TASK_WITH_DEADLINE.search(body)) or (deadlines and _states_deadline(body))


def announcement(item: dict, names: list[str] | None = None, deadlines: bool = True) -> bool:
    """Mail to a crowd that asks nothing of the user: never a reply. With
    deadlines=False, also mail whose only ask is a deadline stated to everyone."""
    return is_broadcast_mail(item) and not asks_me(item, names, deadlines)

"""Check delivery claims against this turn's receipts, independent of routing.

An absent action is as important as a failed one. Keep this separate from the
router's obligations: follow-ups and read-only routes also need verification.
"""
from __future__ import annotations

import re


# What follows the verb when a passive sentence reports someone else's message
# or when it arrived ("The email was sent on Tuesday by Alex.", "…was sent to
# you by Dana.", "…was delivered at 9:02 PM"), not that Harbor sent one.
_REPORTED_FACT = (r"\*{0,2}\s+(?:to\s+(?:you|us)\s+)?"
                  r"(?:(?:by(?!\s+(?:me|harbor)\b)|from|on|at|in|last|yesterday|earlier|today|around|about)\b|\d)")
# After a read and no send, a passive "was sent/delivered" that dates it or says
# what someone did next reports what the read found: "Your email was sent to the
# landlord yesterday.", "…was delivered and Dana read it at 9:14 PM."
_READ_REPORT = re.compile(
    r"\b(?:yesterday|ago|earlier|last\s+(?:night|week|month|year|\w+day)"
    r"|on\s+(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|january|february|march|april|may|june|july"
    r"|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec))\b"
    r"|(?:(?-i:\b[A-Z])\w+|\b(?:she|he|they|who))\s+(?:replied|responded|answered|wrote\s+back|read\s+it|opened\s+it)\b"
    r"|\bby\s+(?:(?!harbor\b)(?-i:[A-Z])\w+|(?:your|his|her|their)\s+\w+)", re.I)
# One narrow exception on top of the read-report rule above, which is otherwise
# exactly as it was: a closed list of times that can only be this chat. A sentence
# with one of them claims this chat's send even after a read ("It was sent just
# now.", "Your message was sent a moment ago."), unless it names who sent it, says
# "to you", cites where it read that, or is a listing ("Sent just now: …").
# Nothing else is added here (no units, app names or "successfully"): every other
# sentence reads exactly as before. Known misses, accepted: "by Mail" style
# phrasings with no marker, "It went out just now", a list dash before "It was sent".
_THIS_CHAT = re.compile(
    r"\b(?:just\s+now|a\s+moment\s+ago|moments\s+ago|a\s+second\s+ago|seconds\s+ago|a\s+minute\s+ago"
    r"|earlier,?\s+in\s+this\s+(?:chat|conversation)|in\s+this\s+chat"
    r"|(?:has\s+)?just\s+(?:been\s+)?sent)\b", re.I)
# An app on its own after "by" is how it went, not a sender ("by Mail", "by Apple
# Mail"); "by Mail Delivery Subsystem" or "by Messages team" is a sender.
_BY_APP_ONLY = (r"(?:apple\s+)?(?:mail|messages|imessage|gmail|outlook)\b"
                r"(?!\s+(?-i:[A-Z])|\s+(?:team|support|delivery|subsystem|server)\b)")
# Who sent it, "to you", or where the read found it: then it is a report.
_REPORTED_BY = re.compile(
    rf"\bby\s+(?!{_BY_APP_ONLY})(?-i:[A-Z])\w*"
    r"|\bby\s+(?:your|his|her|their)\s+(?!(?:request|ask)\b)\w+"
    r"|\bto\s+you\b|\baccording\s+to\b|\bper\s+(?:the|your)\s+(?!(?:request|ask|instructions?)\b)\w+"
    r"|\b(?:shows?|says?)\b", re.I)
# "It was sent", "It's (just) been sent", "It has just been sent", a bare leading
# "Sent" or "Just sent", after an optional "Yes,", "Great —", "Done.", "Sure!" or bold.
_IT_SENT = re.compile(
    r"^\s*(?:\*\*)?(?:(?:yes|yep|great|done|all\s+done|sure|okay|ok)\b[\s,.!:\u2014\u2013-]*)?"
    r"(?:it(?:['\u2019]s|\s+(?:was|has|is))\s+(?:just\s+)?(?:been\s+)?(?:just\s+)?|just\s+)?"
    r"(?:sent|forwarded)\b", re.I)
# A passive message noun, before the base claim pattern's reported-fact test:
# "Your email was sent to Sam earlier in this chat" reads as reported without it.
_NOUN_SENT = re.compile(
    r"^\s*(?:\*\*)?(?:(?:the|your|a)\s+)?(?:message|email|text|report|summary|draft)\s+"
    r"(?:(?:has been|was|is)\s+)?(?:successfully\s+)?(?:sent|delivered|forwarded)\b", re.I)


def _this_chat_send(sentence: str) -> bool:
    """A send sentence carrying one of the closed-list this-chat markers, naming no
    other sender or source and not listing (a marker followed by a colon)."""
    marker = _THIS_CHAT.search(sentence)
    if not marker or re.match(r"\s*:", sentence[marker.end():]):
        return False
    if not (_IT_SENT.search(sentence) or _NOUN_SENT.search(sentence)):
        return False
    return not _REPORTED_BY.search(sentence)


# "I've scheduled it for noon" after one of these is the booking itself.
_BOOKING_WRITES = frozenset({"add_calendar_event", "update_event", "commit_private_meeting",
                             "add_reminder", "update_reminder"})
_MESSAGE_NOUN = r"\b(?:message|email|text|report|summary)\b"
# A clause joined by "and" with another past-tense verb is another action: in
# "I've scheduled the call and added the email thread to its notes" the email
# is not what was scheduled. A send verb is no split: "…and forwarded the
# email to Sam" still claims a message went out.
_ANOTHER_ACTION = re.compile(
    r"\band\s+(?:also\s+)?(?!(?:scheduled|queued|sent|forwarded|delivered|emailed|mailed|texted|messaged"
    r"|replied|responded|answered|shared|posted)\b)\w+ed\b", re.I)


def verify_delivery_claims(text: str, outcomes: list, *, this_chat: bool = True) -> str:
    """``this_chat=False`` is the check without the closed-list exception above:
    tests hold the two side by side to prove that is all that changed."""
    # Inspect declarative status sentences, not quoted evidence, questions,
    # instructions, negations, or future intentions.
    patterns = {
        "sent": r"(?:sent|delivered|forwarded)",
        "scheduled": r"(?:scheduled|queued)",
    }
    claims = set()
    scheduled_message = False
    read_only = (any(outcome.effect == "read" and outcome.status == "succeeded" for _, outcome in outcomes)
                 and not any(outcome.effect in {"sent", "scheduled", "drafted"} for _, outcome in outcomes))
    for line in text.splitlines():
        if line.lstrip().startswith(('>', '"', '`')):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            sentence = re.sub(r"^\s*(?:done|okay|ok)\s*[—–,:-]\s*", "", sentence, flags=re.I)
            # "hasn’t" with a typographic apostrophe is the same negation.
            if '?' in sentence or re.search(
                r"\b(?:not|never|no|haven't|hasn't|didn't|wasn't|isn't|couldn't|"
                r"will|would|should|can|please)\b", sentence.replace("\u2019", "'"), re.I):
                continue
            for effect, verb in patterns.items():
                if effect == 'scheduled' and not re.search(
                        r"\b(?:message|email|text|report|summary|it|this|that)\b", sentence, re.I):
                    continue
                # "Scheduled at 9 PM" is how a scheduling claim reads, so only a
                # sent/delivered sentence can be a report about someone else's mail.
                reported = rf"(?!{_REPORTED_FACT})" if effect == "sent" else ""
                if claim := re.search(
                    rf"^\s*(?:\*\*)?(?:(?P<i>I(?:'ve| have)?\s+(?:successfully\s+)?{verb})|"
                    rf"(?:(?:the|your|a)\s+)?(?:message|email|text|report|summary|draft)\s+"
                    rf"(?:(?:has been|was|is)\s+)?(?:successfully\s+)?{verb}\b{reported})\b",
                    sentence, re.I):
                    if (effect == "sent" and read_only and not claim.group("i")
                            and _READ_REPORT.search(sentence, claim.end())
                            and not (this_chat and _this_chat_send(sentence))):
                        continue
                    claims.add(effect)
                    if effect == "scheduled" and any(
                            re.search(r"\b(?:scheduled|queued)\b", clause, re.I)
                            and re.search(_MESSAGE_NOUN + r"|\bqueued\b", clause, re.I)
                            for clause in _ANOTHER_ACTION.split(sentence)):
                        scheduled_message = True
            if this_chat and "sent" not in claims and _this_chat_send(sentence):
                claims.add("sent")
    successful = {outcome.effect for _, outcome in outcomes if outcome.status == "succeeded"}
    missing = claims - successful
    if ("scheduled" in missing and not scheduled_message
            and any(name in _BOOKING_WRITES and outcome.status == "succeeded" for name, outcome in outcomes)
            and not any(outcome.effect == "scheduled" for _, outcome in outcomes)):
        # Only "it/this/that" was scheduled, a calendar or reminder write
        # succeeded and no scheduled send was tried: the claim is the booking.
        missing.discard("scheduled")
    if not missing:
        return text
    receipts = [outcome.text for _, outcome in outcomes
                if outcome.effect in {"sent", "scheduled", "drafted"}
                and outcome.status == "succeeded"]
    if receipts:
        return "\n".join(receipts)
    return "I haven't sent or scheduled a message in this turn."

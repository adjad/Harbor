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
# An app or device named after "by" is how a message went, not who sent it: "by
# Mail", "by Apple Mail", "by Siri". Only when the name ends the phrase: "by
# Messages team" is a team. Harbor in any form is always Harbor.
_BY_APP = (r"(?:harbor\b"
           r"|(?:apple\s+)?(?:mail|messages|imessage|gmail|outlook|e-?mail|text|sms|whatsapp|slack|discord"
           r"|telegram|signal|siri|icloud)\b(?:\s+app\b)?(?=\s*(?:[.,;:!)\u2014\u2013-]|$)))")
# After a read and no send, a passive "was sent/delivered" that dates it or says
# what someone did next reports what the read found: "Your email was sent to the
# landlord yesterday.", "…was delivered and Dana read it at 9:14 PM.",
# "…sent to Sam 5 minutes ago". Never a time that is this chat ("a minute ago",
# "a moment ago", "earlier in this chat"), and never a "by" that names how or for
# whom Harbor sent it ("by Mail", "by your Mac", "by your request", "by your
# assistant" with no name after it): those claim this turn's send.
_READ_REPORT = re.compile(
    r"\b(?:yesterday|last\s+(?:night|week|month|year|\w+day)|this\s+(?:morning|afternoon|evening|week|month)"
    r"|(?:\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|few|several|many)"
    r"\s+(?:hours?|days?|weeks?|months?|years?)\s+ago"
    r"|(?:\d+|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|forty|fifty|few|several)"
    r"\s+minutes\s+ago"
    r"|earlier(?!,?\s+in\s+(?:this|our|the)\s+(?:chat|conversation)\b)"
    r"|on\s+(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|january|february|march|april|may|june|july"
    r"|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec))\b"
    r"|(?:(?-i:\b[A-Z])\w+|\b(?:she|he|they|who))\s+(?:replied|responded|answered|wrote\s+back|read\s+it|opened\s+it)\b"
    rf"|\bby\s+(?:(?!{_BY_APP})(?-i:[A-Z])\w+"
    r"|(?:your|his|her|their)\s+(?!(?:assistant\b(?!\s+(?-i:[A-Z]))|request|behalf|instructions?|approval"
    r"|command|ask|mac|macbook|iphone|phone|computer|laptop|device|account|(?:apple\s+)?mail|gmail|outlook"
    r"|icloud|e-?mail)\b)\w+)", re.I)
# "It was sent just now": "it" (or a bare "Sent") with a time that can only be this
# chat claims this turn's send, whatever was read. "It was sent to Robin" alone stays
# a reply about someone's message: "it" is too often a package or a form to check by
# itself, and a false replace costs the whole answer where a miss costs one sentence.
_IT_SENT = re.compile(
    r"^\s*(?:\*\*)?(?:(?:yes|yep|yeah|great|good\s+news|all\s+set|okay|ok|done)\s*[,!:\u2014\u2013-]+\s*)?"
    r"(?:it(?:['\u2019]s|\s+(?:was|is|has))\s+)?(?:just\s+)?(?:been\s+)?(?:just\s+)?(?:successfully\s+)?"
    r"(?:sent|forwarded)\b", re.I)
_THIS_CHAT_TIME = re.compile(
    r"\b(?:just\s+(?:been\s+)?(?:now|sent|forwarded)|right\s+now|a\s+(?:moment|second|minute)\s+ago"
    r"|moments\s+ago|seconds\s+ago)\b", re.I)
# Only with nothing read: after a read, "It was sent successfully." is what the read
# showed (a Sent folder, a tracking page) as often as a claim.
_SUCCESSFULLY = re.compile(r"\bsuccessfully\b", re.I)
# The sentence says who sent it or where the fact comes from: a report, not a claim.
_IT_SOURCED = re.compile(rf"\bto\s+you\b|\baccording\s+to\b|\bper\b|\bshows?\b|\bsays?\b"
                         rf"|\bby\s+(?!{_BY_APP})(?-i:[A-Z])\w+", re.I)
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


def verify_delivery_claims(text: str, outcomes: list) -> str:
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
                            and _READ_REPORT.search(sentence, claim.end())):
                        continue
                    claims.add(effect)
                    if effect == "scheduled" and any(
                            re.search(r"\b(?:scheduled|queued)\b", clause, re.I)
                            and re.search(_MESSAGE_NOUN + r"|\bqueued\b", clause, re.I)
                            for clause in _ANOTHER_ACTION.split(sentence)):
                        scheduled_message = True
            if ((it_sent := _IT_SENT.search(sentence))
                    and (_THIS_CHAT_TIME.search(sentence) or (not read_only and _SUCCESSFULLY.search(sentence)))
                    and not _IT_SOURCED.search(sentence) and not _READ_REPORT.search(sentence, it_sent.end())):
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

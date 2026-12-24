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

# Non-delivery mutation families verified alongside outbound delivery claims:
# each domain names the tools whose succeeded outcome backs a declarative claim.
_MUTATION_DOMAINS: dict[str, tuple[re.Pattern, frozenset[str]]] = {
    "calendar": (
        re.compile(
            r"^\s*(?:\*\*)?(?:"
            r"(?P<i>I(?:'ve| have)?\s+(?:just\s+|now\s+|successfully\s+)?(?:added|created|moved|rescheduled|updated|cancel+ed|deleted|removed))\b"
            r"(?:[^.?!]{0,60}\b(?:to|(?<!based\s)on|from|in)\s+(?:your|the|my)\s+calendar\b(?!\s+(?:reads?|data|entries|schedule)\b)|[^.?!]{0,40}\bcalendar\s+(?:event|entry|block|invite)\b)"
            r"|(?:(?:the|your|a)\s+)?calendar\s+(?:event|entry|block)\s+(?:(?:has been|was|is)\s+)?(?:now\s+|successfully\s+)?"
            r"(?:added|created|moved|rescheduled|updated|cancel+ed|deleted|removed)\b"
            r")",
            re.I,
        ),
        frozenset({"add_calendar_event", "update_event", "cancel_event", "commit_private_meeting"}),
    ),
    "reminder": (
        re.compile(
            r"^\s*(?:\*\*)?(?:"
            r"(?P<i>I(?:'ve| have)?\s+(?:just\s+|now\s+|successfully\s+)?(?:set|created|added|updated|completed|marked|cancel+ed|deleted|removed|cleared))\b"
            r"[^.?!]{0,40}\breminders?\b"
            r"|(?:(?:the|your|a)\s+)?reminders?\s+(?:(?:has been|have been|was|were|is|are)\s+)?(?:now\s+|successfully\s+)?"
            r"(?:set|created|added|updated|completed|cancel+ed|deleted|removed|cleared)\b"
            r")",
            re.I,
        ),
        frozenset({"add_reminder", "update_reminder", "complete_reminder", "cancel_event",
                   "clear_reminders", "clear_past_reminders"}),
    ),
    "note": (
        re.compile(
            r"^\s*(?:\*\*)?(?:"
            r"(?P<i>I(?:'ve| have)?\s+(?:just\s+|now\s+|successfully\s+)?(?:created|saved|added|appended|updated|deleted|removed))\b"
            r"(?:[^.?!]{0,40}\b(?:to|in|from)\s+(?:your|the|my|apple)\s+notes?\b(?!\s+format\b)"
            r"|[^.?!]{0,40}\b(?:a|the|your|my|this|that)\s+notes?\b(?!\s+format\b))"
            r"|(?:(?:the|your|a)\s+)?note\s+(?:(?:has been|was|is)\s+)?(?:now\s+|successfully\s+)?"
            r"(?:created|saved|updated|deleted|removed)\b"
            r")",
            re.I,
        ),
        frozenset({"create_note", "append_note", "delete_note",
                   "save_knowledge", "edit_knowledge", "delete_knowledge"}),
    ),
    "file": (
        re.compile(
            r"^\s*(?:\*\*)?(?:"
            r"(?P<i>I(?:'ve| have)?\s+(?:just\s+|now\s+|successfully\s+)?(?:written|wrote|saved|moved|organized|deleted|removed))\b"
            r"[^.?!]{0,40}\b(?:file|files|document|spreadsheet|attachment)\b"
            r"|(?:(?:the|your|a)\s+)?(?:file|document|spreadsheet|attachment)\s+(?:(?:has been|was|is)\s+)?(?:now\s+|successfully\s+)?"
            r"(?:written|saved|moved|organized|deleted|removed)\b"
            r")",
            re.I,
        ),
        frozenset({"write_file", "move_path", "organize_files",
                   "save_email_attachment", "write_document", "spreadsheet_ops"}),
    ),
}
_ALL_MUTATION_TOOLS = frozenset().union(*(tools for _, tools in _MUTATION_DOMAINS.values()))


_BACKREF_RE = re.compile(r"\b(?:earlier|previously|yesterday|already|before)\b", re.I)


def verify_delivery_claims(text: str, outcomes: list, *, earlier_effects: bool = False) -> str:
    # Inspect declarative status sentences, not quoted evidence, questions,
    # instructions, negations, or future intentions.
    patterns = {
        "sent": r"(?:sent|delivered|forwarded)",
        "scheduled": r"(?:scheduled|queued)",
    }
    claims = set()
    mutation_claims: set[str] = set()
    scheduled_message = False
    read_only = (any(outcome.effect == "read" and outcome.status == "succeeded" for _, outcome in outcomes)
                 and not any(outcome.effect != "read" for _, outcome in outcomes))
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
            for domain, (rx, _) in _MUTATION_DOMAINS.items():
                if m := rx.search(sentence):
                    if earlier_effects and _BACKREF_RE.search(sentence):
                        continue
                    if (read_only and not m.group("i")
                            and (_READ_REPORT.search(sentence, m.end())
                                 or re.search(_REPORTED_FACT, sentence[m.end():], re.I))):
                        continue
                    mutation_claims.add(domain)
    successful = {outcome.effect for _, outcome in outcomes if outcome.status == "succeeded"}
    succeeded_tools = {name for name, outcome in outcomes if outcome.status == "succeeded"}
    missing = claims - successful
    if ("scheduled" in missing and not scheduled_message
            and any(name in _BOOKING_WRITES and outcome.status == "succeeded" for name, outcome in outcomes)
            and not any(outcome.effect == "scheduled" for _, outcome in outcomes)):
        # Only "it/this/that" was scheduled, a calendar or reminder write
        # succeeded and no scheduled send was tried: the claim is the booking.
        missing.discard("scheduled")
    missing_mutations = {
        domain for domain in mutation_claims
        if not (succeeded_tools & _MUTATION_DOMAINS[domain][1])
    }
    if not missing and not missing_mutations:
        return text
    if missing:
        receipts = [outcome.text for _, outcome in outcomes
                    if outcome.effect in {"sent", "scheduled", "drafted"}
                    and outcome.status == "succeeded"]
        if receipts:
            return "\n".join(receipts)
        return "I haven't sent or scheduled a message in this turn."
    mut_receipts = [outcome.text for name, outcome in outcomes
                    if name in _ALL_MUTATION_TOOLS and outcome.status == "succeeded"]
    if mut_receipts:
        return "\n".join(mut_receipts)
    return "I haven't made that change in this turn."

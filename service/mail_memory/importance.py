"""Which mail suggestions are important enough for the Brief.

The user's rule (2026-10-26): mail memory runs in the background and shows a
suggestion on the Brief "only if it is important". Everything else is still
stored, with the reason it was held back, so the bar can be tuned from counts.

IMPORTANT rules:
- A suggestion is shown only when it is due within SHOW_DAYS (the API's
  window), is not suspicious, and has one of these reasons:
  - "yours":       the user's own Sent mail promised it.
  - "person":      a real person wrote to the user (Inbox, not bulk, not a
                   no-reply sender, Mail's Primary category or none recorded).
  - "money":       a bill, invoice, payment due, rent, tuition, fee, refund, tax
                   return, or an amount of money.
  - "account":     a named thing that expires, renews or lapses (passport,
                   licence, visa, insurance, lease, card, registration, trial...),
                   or a password or account that is locked, reset or expiring.
  - "appointment": a dated appointment, flight, check-in, reservation, interview,
                   exam, court or jury date, permission slip or overdue item.
  - "deadline":    a plain deadline or due date, from a person or Mail's
                   Transactions or Updates category (a school, a city office, an
                   account's notice files there).
  - "low:bulk_deadline": a plain deadline in automated mail with no such category
                   (a newsletter, a mailing list, an applicant-tracking system):
                   shown, after every other suggestion.
- The owner's rule: important mail is never filtered out. The money, account,
  appointment and deadline checks run before the promotional one, so "Home sale
  closing: documents due Dec 4" or "Offer letter: sign by Friday" is shown.
- Never shown: suspicious items, and automated mail that reads as a sale or offer
  with none of those signals (an amount alone, "$20 off", is not a bill there, nor
  is a sale's "last day"). Held items are kept, counted (`Store.stats` held_recent)
  and listed on request (`Store.held`).
- Code decides, from the item's verbatim quote and the email's index metadata.
  The model is never asked whether something matters.
"""
from __future__ import annotations

import re

from service.mail_memory.extract import _PROMOTIONAL, PRIMARY, TRANSACTIONS, UPDATES

SHOW_DAYS = 30
LOW_PREFIX = "low:"

_AMOUNT = r"(?:[$€£¥₹]\s?\d|\b\d[\d,.]*\s?(?:usd|eur|gbp|dollars?)\b)"
_AMOUNT_RE = re.compile(_AMOUNT, re.I)
_MONEY_WORD = re.compile(
    r"\b(?:bill(?:ed|ing)?|invoice|payment|autopay|amount due|balance due|rent|tuition|fees?|refund|"
    r"tax(?:es)? (?:due|return|bill|payment)|file your (?:tax )?return|pay (?:by|before|your|the)\b)", re.I)
_THINGS = (r"passport|licen[cs]e|visa|insurance|lease|registration|subscription|membership|certificate|"
           r"domain|permit|warranty|trial|card|policy|plan|contract")
_LAPSES = r"expir\w*|renew\w*|lapse\w*|ends?|ending"
_ACCOUNT = re.compile(
    rf"\b(?:{_THINGS})\b[^.\n]{{0,40}}?\b(?:{_LAPSES})\b|\b(?:expir\w*|renew\w*)\b[^.\n]{{0,40}}?\b(?:{_THINGS})\b|"
    r"\b(?:password|sign[- ]in|account)\b[^.\n]{0,30}?\b(?:expir\w*|reset|locked|suspended|compromised|closing)\b",
    re.I)
_APPOINTMENT = re.compile(
    r"\b(?:appointment|flight|check-?in|reservation|booking|interview|exam|court|hearing|jury|summons|"
    r"permission slip|overdue)\b", re.I)
_DEADLINE = re.compile(r"\b(?:deadline|due|last day|no later than|rsvp|cut-?off|sign(?:ed)? by|"
                       r"sign and return)\b", re.I)
# A sale's own deadline ("last day to save", "offer ends") is no obligation: in mail that
# reads as promotional only these words make a deadline.
_FIRM_DEADLINE = re.compile(r"\b(?:deadline|due|no later than|rsvp|sign(?:ed)? by|sign and return)\b", re.I)
_NO_REPLY = re.compile(r"\b(?:no-?reply|do-?not-?reply|notifications?|alerts?|mailer|news(?:letter)?)@", re.I)


def still_owed(text: str) -> bool:
    """Money owed or a lapsing account, which still matters after its day (an overdue bill)."""
    return _MONEY_WORD.search(text) is not None or _ACCOUNT.search(text) is not None


def judge(item: dict, message: dict) -> tuple[bool, str]:
    """(important, why). `why` names the reason shown ("low:<reason>" shown last), or
    "held:<reason>"."""
    if item.get("suspicious"):
        return False, "held:suspicious"
    if message.get("box") == "sent":
        return True, "yours"
    text = f"{item.get('what', '')} {item.get('evidence', '')} {item.get('date_phrase', '')}"
    headers = f"{message.get('subject', '')} {message.get('sender', '')}"
    category = message.get("category", -1)
    automated = (bool(message.get("bulk")) or category in (TRANSACTIONS, UPDATES)
                 or _NO_REPLY.search(str(message.get("sender") or "")) is not None)
    if not automated and category in (PRIMARY, -1):
        return True, "person"
    promotional = _PROMOTIONAL.search(headers) is not None or _PROMOTIONAL.search(text) is not None
    if _MONEY_WORD.search(text) or (not promotional and _AMOUNT_RE.search(text)):
        return True, "money"
    if _ACCOUNT.search(text):
        return True, "account"
    if _APPOINTMENT.search(text):
        return True, "appointment"
    if (_FIRM_DEADLINE if promotional else _DEADLINE).search(text):
        return (True, "deadline") if category in (TRANSACTIONS, UPDATES) else (True, LOW_PREFIX + "bulk_deadline")
    if promotional:
        return False, "held:promotional"
    return False, "held:no_signal"

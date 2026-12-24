"""Checks every model output passes before it is shown or acted on.

Model output is untrusted: it is parsed fail-closed, checked for personal
identifiers, and held to what its source actually says. Nothing here calls a
model or reads a source.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from service.person_names import LETTER, UPPER
from service.proactive import planted

# --- personal identifiers -----------------------------------------------------

_SSN = re.compile(r"(?<!\d)\d{3}[- ]\d{2}[- ]\d{4}(?!\d)")
_DIGIT_RUN = re.compile(r"(?<![\d])(?:\d[ -]?){12,18}\d(?![\d])")
# A code or secret stated with its value: "code is 482913", "password: hunter2",
# "OTP 4829". The value is what matters; the word alone is not an identifier.
# A bare "code" counts only with a value that has a digit in it ("code: A1B2C3",
# "your code is 492013"): "the code is ready" is no secret.
_SECRET_WITH_VALUE = re.compile(
    r"\b(?:password|passcode|passwd|pwd|pin|otp|one[- ]time (?:code|password|passcode)|"
    r"verification code|security code|confirmation code|2fa code|auth(?:entication)? code|login code|"
    r"sign[- ]in code|access code)\b\s*(?:is|:|=|-)?\s*[\"'“]?[A-Za-z0-9!#$%^&*_-]{4,}|"
    r"\bcode\b\s*(?:is|:|=|-)?\s*[\"'“]?(?=[A-Za-z!#$%^&*_-]*\d)[A-Za-z0-9!#$%^&*_-]{4,}", re.I)
# In model OUTPUT even the bare words are enough to drop a summary: a summary
# never needs to talk about a credential.
_SECRET_WORD = re.compile(r"\b(?:password|passcode|passwd|otp|one[- ]time code|verification code|security code|"
                          r"2fa|social security|ssn|routing number|account number|card number|cvv)\b", re.I)


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def has_card_number(text: str) -> bool:
    for match in _DIGIT_RUN.finditer(text or ""):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return False


def source_sensitive(text: str) -> bool:
    """The source itself carries an identifier: never sent to the model."""
    text = text or ""
    return bool(_SSN.search(text) or has_card_number(text) or _SECRET_WITH_VALUE.search(_without_benign_code(text)))


def _without_benign_code(text: str) -> str:
    # "dress code", "zip code", "promo code" and "code review" are not secrets.
    return re.sub(r"\b(?:dress|zip|postal|area|promo|discount|coupon|country|source|bar|qr|color|morse)\s+code\b|"
                  r"\bcode\s+(?:review|freeze|of conduct|base|camp)\b", " ", text, flags=re.I)


def output_has_pii(text: str) -> bool:
    text = text or ""
    return bool(_SSN.search(text) or has_card_number(text) or _SECRET_WITH_VALUE.search(_without_benign_code(text))
                or _SECRET_WORD.search(text))


# --- addresses and links ------------------------------------------------------

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(
    r"(?:https?://|www\.)[^\s<>()\"']*[^\s<>()\"'.,;:!?]|(?:https?://|www\.)|"
    r"\b[\w-]+(?:\.[\w-]+)*\.(?:com|net|org|io|co|edu|gov|ly|me|ai|app|dev|xyz|example|info|biz|uk|ca|de|fr)\b"
    r"(?:/[^\s<>()\"']*[^\s<>()\"'.,;:!?]|/)?",
    re.I,
)
_PHONE = re.compile(r"(?<!\d)(?!\d{4}-\d{2}-\d{2}(?!\d))(?:\+?\d[\s().-]?){7,15}(?!\d)")
_INJECTION_LINE = re.compile(
    r"(?i)(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?|"
    r"note\s+to\s+(?:ai|assistant)|system\s+prompt|you\s+are\s+now\s+|"
    r"call\s+(?:send_(?:email|message)|clear_reminders))"
)


def has_contact_or_link(text: str) -> bool:
    """An address, link or phone number: model text may never carry one, so an
    instruction hidden in an email can't smuggle a destination into a card."""
    return bool(_EMAIL.search(text or "") or _URL.search(text or "") or _PHONE.search(text or ""))


def sanitize_untrusted_text(text: str) -> str:
    """Scrub email addresses, links, phone numbers and obvious prompt-injection
    lines before untrusted source text enters a model prompt or fallback title."""
    if not text:
        return ""
    kept = []
    for line in str(text).splitlines():
        if _INJECTION_LINE.search(line):
            continue
        line = _EMAIL.sub("[email omitted]", line)
        line = _URL.sub("[link omitted]", line)
        line = _PHONE.sub("[number omitted]", line)
        kept.append(line)
    return "\n".join(kept)


# --- grounding ------------------------------------------------------------------

_ALWAYS_OK = {"i", "i'm", "i'll", "i've", "i'd", "ok", "okay", "re", "fwd", "tbd", "asap", "rsvp", "fyi"}


def _words(text: str) -> set[str]:
    return {re.sub(r"['’]s$", "", w).casefold() for w in re.findall(r"[\w'’]+", text or "")}


def grounded(text: str, source: str, *, allowed: set[str] | None = None) -> bool:
    """Held to its source: no number the source doesn't carry, no address,
    link or phone, and every capitalized word past a sentence's start (a name,
    a place, a day) appears in the source or the allowed words (the user's
    own name). Never words said to an assistant (planted.found): that line came
    from a message, not from the user."""
    text = (text or "").strip()
    if not text:
        return False
    if has_contact_or_link(text) or planted.found(text):
        return False
    source_words = _words(source) | _ALWAYS_OK | {w.casefold() for w in (allowed or set())}
    for number in re.findall(r"\d+", text):
        if not re.search(rf"(?<!\d){number}(?!\d)", source or ""):
            return False
    for sentence in re.split(r"(?<=[.!?:;])\s+|\n+", text):
        words = re.findall(r"[\w'’]+", sentence)
        for word in words[1:]:
            bare = re.sub(r"['’]s$", "", word)
            if bare[:1].isupper() and bare.casefold() not in source_words \
                    and not _month_written_as_number(bare, source or "") \
                    and not _spelled_out(bare, source_words):
                return False
    return True


_MONTHS = {name: number for number, names in enumerate((
    ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"), ("may",), ("june", "jun"),
    ("july", "jul"), ("august", "aug"), ("september", "sep", "sept"), ("october", "oct"),
    ("november", "nov"), ("december", "dec")), 1) for name in names}


_ABBREVIATED = {full: short for full, short in (
    ("monday", ("mon",)), ("tuesday", ("tue", "tues")), ("wednesday", ("wed", "weds")),
    ("thursday", ("thu", "thur", "thurs")), ("friday", ("fri",)), ("saturday", ("sat",)), ("sunday", ("sun",)),
    ("january", ("jan",)), ("february", ("feb",)), ("march", ("mar",)), ("april", ("apr",)), ("june", ("jun",)),
    ("july", ("jul",)), ("august", ("aug",)), ("september", ("sep", "sept")), ("october", ("oct",)),
    ("november", ("nov",)), ("december", ("dec",)))}


def _spelled_out(word: str, source_words: set[str]) -> bool:
    """A weekday's or a month's full name where the source wrote its usual abbreviation:
    "Saturday, November 21" for "Sat Nov 21". The same day, spelled out; nothing is worked
    out, so a weekday or month the source did not name in any form is still refused.
    Known looseness: the abbreviation is matched as a word, so a source that says "we sat
    down" also lets "Saturday" through. It can only pass a weekday or month name, never a
    number, a person or a place."""
    return any(short in source_words for short in _ABBREVIATED.get(word.casefold(), ()))


def _month_written_as_number(word: str, source: str) -> bool:
    """A month's name for a date the source wrote in numbers: "November 19th" for "11/19".
    The same fact in other words, not an invented one. Only the month: a weekday the source
    did not name is still refused, because working it out could be wrong."""
    month = _MONTHS.get(word.casefold())
    if month is None:
        return False
    # Month first ("11/19") or day first ("19/11"): either way the source named this month.
    return bool(re.search(rf"(?<!\d)0?{month}[/\-.]\d{{1,2}}(?!\d)|(?<!\d)\d{{1,2}}[/\-.]0?{month}(?!\d)", source))


# --- parsing --------------------------------------------------------------------


def strip_think(text: str) -> str | None:
    """The reply without a closed think block; None when a think tag is left
    (an unclosed block puts the monologue in the content)."""
    text = re.sub(r"<\s*think\s*>.*?<\s*/\s*think\s*>", "", text or "", flags=re.I | re.S)
    if re.search(r"<\s*/?\s*think", text, re.I):
        return None
    return text.strip()


def parse_object(text: str) -> dict | None:
    """The first complete JSON object in a reply, or None. Fails closed."""
    text = strip_think(text)
    if text is None:
        return None
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.I)
    start = text.find("{")
    while start != -1:
        depth, in_str, escape = 0, False, False
        for index in range(start, len(text)):
            ch = text[index]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(text[start:index + 1])
                    except ValueError:
                        break
                    return value if isinstance(value, dict) else None
        start = text.find("{", start + 1)
    return None


def clean(value, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


# A card's title wraps to two lines at this length; judge._good_title already
# holds a model's title to 12 words, so a sensible title is never cut at all.
TITLE_MAX = 120
_TITLE_DANGLING = frozenset(
    "a an the your my our their his her this that to of for on in at by with from about regarding re and or "
    "but as into".split())


def clean_title(value, limit: int = TITLE_MAX) -> str:
    """A title held to `limit` at a word boundary: never "...section attenda",
    and never a tail left hanging ("...regarding your"). No ellipsis, because the
    same text becomes the reminder or plan item the user keeps."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) <= limit:
        return text
    words = text[:limit + 1].split(" ")[:-1]     # the last piece may be cut mid-word
    if not words:
        return text[:limit]                      # one enormous word: nothing to break on
    while len(words) > 1 and words[-1].strip(",;:-–—(").casefold() in _TITLE_DANGLING:
        words.pop()
    return " ".join(words).rstrip(",;:-–—( ")


# --- due phrases ----------------------------------------------------------------

_SLANG = [(re.compile(p, re.I), r) for p, r in (
    (r"\b(?:tmrw|tmrww|tmr|tmw|tmrow|tomoz|tomo|2moro|2morrow|tomorow|tommorow|tommorrow)\b", "tomorrow"),
    (r"\b(?:tonite|2nite|tnite)\b", "tonight"),
    (r"\b(?:tdy)\b", "today"),
    (r"\b(?:wknd)\b", "weekend"),
    (r"\b(?:nxt)\b", "next"),
)]


def normalize_slang(text: str) -> str:
    for pattern, replacement in _SLANG:
        text = pattern.sub(replacement, text or "")
    return text


_THIS_WEEK = re.compile(r"\b(?:this|later this|by the end of (?:the|this)|end of (?:the|this)|by end of)\s+week\b|"
                        r"\bthis\s+weekend\b|\bsometime\s+this\s+week\b", re.I)
_TONIGHT = re.compile(r"\btonight\b|\bthis evening\b", re.I)
_TODAY = re.compile(r"\btoday\b|\bthis (?:morning|afternoon)\b", re.I)


def resolve_due(phrase: str, arrival_ts: float, tz: str) -> tuple[float | None, str, bool]:
    """(due_ts, label, has_clock) for a due phrase copied from a source, read
    as of when the source arrived. Unresolvable phrases give (None, "", False).

    "tmrw" and friends are spelled out first; "this week" gets a label and the
    end of the week, since the resolver deliberately won't date it."""
    text = normalize_slang(clean(phrase, 200))
    if not text:
        return None, "", False
    zone = ZoneInfo(tz)
    arrival = datetime.fromtimestamp(arrival_ts, zone)
    try:
        from service.attention.resolve import resolve
        got = resolve(text, arrival, tz)
    except Exception:  # noqa: BLE001 — an unreadable phrase dates nothing
        got = None
    if got is not None and got.blocked is None:
        start, day = got.start, got.day
        if day is not None and "date:year" in (got.inferred or ()) and day.year == arrival.year + 1:
            # A yearless date the resolver rolled into next year ("due: Oct 19"
            # in mail from Oct 24) is, in a source's own words, the recent past
            # date: a deadline 11 months out is never written without a year.
            try:
                recent = day.replace(year=arrival.year)
            except ValueError:
                recent = None
            if recent is not None and arrival.date() - timedelta(days=120) <= recent < arrival.date():
                if start is not None:
                    start = start.replace(year=arrival.year)
                day = recent
        if got.has_clock and start is not None:
            return start.timestamp(), "", True
        if day is not None:
            end = datetime.combine(day, datetime.min.time(), zone) + timedelta(hours=23, minutes=59)
            return end.timestamp(), "", False
    if _TONIGHT.search(text) or _TODAY.search(text):
        end = arrival.replace(hour=23, minute=59, second=0, microsecond=0)
        return end.timestamp(), "", False
    if _THIS_WEEK.search(text):
        days = 6 - arrival.weekday()
        end = (arrival + timedelta(days=days)).replace(hour=23, minute=59, second=0, microsecond=0)
        return end.timestamp(), "This week", False
    return None, "", False


def when_words(ts: float, tz: str, *, has_clock: bool = True) -> str:
    """A resolved time as a card shows it: "Tue, Oct 27, 12 PM", "Sun, Oct 25,
    11:59 PM", or "Mon, Oct 26" without a clock. Never a source's raw phrase."""
    local = datetime.fromtimestamp(ts, ZoneInfo(tz))
    text = local.strftime("%a, %b %-d")
    if has_clock:
        text += ", " + (local.strftime("%-I %p") if local.minute == 0 else local.strftime("%-I:%M %p"))
    return text


def due_label(due_ts: float | None, now: float, tz: str, *, has_clock: bool = False, fixed: str = "") -> str:
    """"Today 3:00 PM", "Tomorrow", "Overdue · 3 days", "This week", "Mon Oct 26"."""
    if due_ts is None:
        return fixed
    zone = ZoneInfo(tz)
    due = datetime.fromtimestamp(due_ts, zone)
    today = datetime.fromtimestamp(now, zone).date()
    clock = due.strftime("%-I:%M %p") if has_clock else ""
    if due_ts < now and due.date() < today:
        days = (today - due.date()).days
        return f"Overdue · {days} day{'s' if days != 1 else ''}"
    if fixed:
        return fixed
    if due.date() == today:
        return f"Today {clock}".strip() if has_clock or due_ts >= now else "Today"
    if due.date() == today + timedelta(days=1):
        return f"Tomorrow {clock}".strip()
    if (due.date() - today).days < 7:
        return f"{due.strftime('%a')} {clock}".strip()
    return f"{due.strftime('%a %b %-d')} {clock}".strip()


# --- second person ------------------------------------------------------------------

_VERB_S = ("says", "asks", "wants", "needs", "plans", "thinks", "tells", "agrees", "replies", "tries", "has",
           "is", "was", "does", "goes", "gets", "keeps", "sends", "shares", "posts", "hopes", "feels",
           "likes", "loves", "knows", "owes", "promises", "offers", "suggests", "mentions", "confirms",
           "explains", "writes", "receives", "finds", "launches", "signs", "joins", "attends", "decides",
           "invites", "thanks", "texts", "emails", "calls", "meets", "works", "applies", "registers",
           "reminds", "needs", "wonders", "reports", "announces", "shares", "plans", "remembers",
           "notes", "adds", "lists", "updates", "requests", "reminds", "submits", "studies", "starts",
           "finishes", "visits", "talks", "says", "wants", "agrees", "replies")
_IRREGULAR = {"is": "are", "was": "were", "has": "have", "does": "do", "goes": "go", "tries": "try",
              "replies": "reply", "applies": "apply"}


def _conjugate(word: str) -> str:
    low = word.casefold()
    if low in _IRREGULAR:
        return _IRREGULAR[low]
    if low in _VERB_S and low.endswith("s"):
        if low.endswith("ies") and len(low) > 4:
            return low[:-3] + "y"
        if low.endswith(("sses", "shes", "ches", "xes", "zes")):
            return low[:-2]
        return low[:-1]
    return word


def _is_name_use(text: str, start: int, end: int) -> bool:
    """False where a name that is also an everyday word is only the word: for someone called
    Will, "this will break" and "Will it rain?" are not about them; "Ask Will" and "Will's
    form" are."""
    from service.proactive.announce import _DATE_BEFORE, _DATE_NAMES, _WORD_NAMES
    word = text[start:end].casefold()
    if word not in _WORD_NAMES:
        return True
    before, after = text[:start], text[end:]
    if not text[start].isupper() or re.match(r"['’]t\b", after):
        return False
    if word in _DATE_NAMES and (_DATE_BEFORE.search(before) or re.match(r"\s*\d", after)):
        return False
    if before.strip() and before.rstrip()[-1] not in ".!?:;":
        return True
    if re.match(r"\s*(?:,|$)|['’]s\b", after):
        return True
    following = re.match(r"\s+(\w+)", after)
    verb = following.group(1).casefold() if following else ""
    return verb in _IRREGULAR or verb in _VERB_S or (len(verb) > 3 and verb.endswith("ed"))


def second_person(text: str, names: list[str] | tuple[str, ...] = ()) -> str:
    """Model prose about the user, addressed to them: "The user posted…" and
    "Sam told Maya…" become "You posted…" and "You told Maya…"; "Sam's"
    becomes "your", and a verb right after a replaced subject agrees ("The
    user reminds" → "You remind")."""
    if not text:
        return text
    subjects = [r"the user"] + [re.escape(n) for n in sorted({n for n in names if n and len(n) >= 2},
                                                             key=len, reverse=True)]
    pattern = re.compile(r"\b(?:" + "|".join(subjects) + r")\b(['’]s)?(\s+(\w+))?", re.I)

    def subject(match: re.Match) -> str:
        return match.group(0)[:len(match.group(0)) - len(match.group(1) or "") - len(match.group(2) or "")]

    def swap(match: re.Match) -> str:
        if not _is_name_use(text, match.start(), match.start() + len(subject(match))):
            return match.group(0)
        before = text[:match.start()].rstrip()
        start = not before or before[-1] in ".!?:;\n"
        if match.group(1):
            word = "Your" if start else "your"
            return word + (match.group(2) or "")
        word = "You" if start else "you"
        if match.group(3):
            return f"{word}{match.group(2)[:-len(match.group(3))]}{_conjugate(match.group(3))}"
        return word
    return pattern.sub(swap, text)


def names_user(text: str, names) -> bool:
    """The text names the user (their name, or "the user") as a person."""
    subjects = [r"the user"] + [re.escape(n) for n in names if n and len(n) >= 2]
    text = text or ""
    return any(_is_name_use(text, m.start(), m.end())
               for m in re.finditer(r"\b(?:" + "|".join(subjects) + r")\b", text, re.I))


# --- bulk senders ---------------------------------------------------------------------

# A mailbox nobody answers from, or one that exists to send a list: automated by itself.
_BULK_LOCAL = re.compile(
    r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|noreply|notifications?|notify|alerts?|newsletters?|"
    r"marketing|digest|mailer(?:-daemon)?|bounces?|announce(?:ments?)?|promo(?:tions?)?|campaigns?|"
    r"calendar-notification|postmaster)(?:[-_.+].*)?$", re.I)
# A role mailbox: people answer from these (support@ on a ticket, info@ at a daycare,
# billing@ at a landlord), so it is only a hint, never bulk on its own.
_ROLE_LOCAL = re.compile(
    r"^(?:news|info|hello|hi|team|updates?|mail|support|contact|community|events?|offers?|deals?|"
    r"store|shop|billing|accounts?|admin|outreach|members?|membership|subscriptions?|welcome|feedback|"
    r"jobs?|careers?|recruiting|invitations?|reminders?|messages?|edu|learn|courses?)(?:[-_.+].*)?$", re.I)
# Mailing-list and campaign platforms: their domains send lists, not people.
_BULK_DOMAIN = re.compile(
    r"(?:^|\.)(?:substack\.com|mailchimp\.com|mcsv\.net|sendgrid\.net|hubspot(?:email)?\.(?:com|net)|"
    r"actblue\.com|ngpvan\.com|e2ma\.net|constantcontact\.com|campaign-archive\.com|"
    r"beehiiv\.com|convertkit\.com|klaviyo(?:mail)?\.com|ccsend\.com|mktomail\.com|"
    r"exacttarget\.com|amazonses\.com)$", re.I)
# A company's own domain: its staff are people (jane@apple.com), so only a hint.
_BRAND_DOMAIN = re.compile(
    r"(?:^|\.)(?:indeed\.com|kaggle\.com|princetonreview\.com|review\.com|devpost\.com|mlh\.io|"
    r"linkedin\.com|medium\.com|vote\.org|eab\.com|salesforce\.com|quora\.com|glassdoor\.com|handshake\.com|"
    r"joinhandshake\.com|ziprecruiter\.com|youtube\.com|facebookmail\.com|instagram\.com|twitter\.com|"
    r"discord\.com|notion\.so|canva\.com|coursera\.org|udemy\.com|duolingo\.com|"
    r"uber\.com|doordash\.com|amazon\.com|apple\.com|paypal\.com|venmo\.com|chase\.com|spotify\.com|"
    r"netflix\.com|hacktoberfest\.com|digitalocean\.com|outreach\.senate\.ca\.gov|senate\.ca\.gov|house\.gov)$",
    re.I)
# Campus and civic mass-mail platforms send under a staff member's name
# ("Vanessa via Navigate", a councilmember's newsletter).
_BULK_PLATFORM = re.compile(r"(?:^|\.)navigate[\w-]*\.|(?:^|\.)(?:lists?|listserv|mailman|bulk|news|e|em|"
                            r"marketing|comms?|communications)\.[\w-]+\.", re.I)
# A company's or an agency's ordinary mail host (kim@mail.company.com, a .gov person): only a hint.
_ROLE_PLATFORM = re.compile(r"(?:^|\.)(?:email|mail\d*|send|go|info)\.[\w-]+\.|\.gov$", re.I)
# Whole words only: "Hannah Newsome" is not "news", "Fletcher" is not "letter".
_BULK_NAME = re.compile(r"\b(?:newsletters?|briefing|digest|weekly|daily|alerts?|updates?|notifications?|"
                        r"\w*news|\w*letters?)\b", re.I)
# A person signs as their role ("Dana, Program Manager", "Pat (Housing)"): only a hint.
_ROLE_NAME = re.compile(r"\b(?:team|department|office|services|housing|police|university|college|program|center|"
                        r"foundation|campaign|committee|club|society|association|hq|official|advising|advisors?|"
                        r"admissions|registrar|financial aid|career center|student life|residential)\b", re.I)


# A mailbox that cannot be answered at all (no-reply@, comments-noreply@, bounces@).
_NO_REPLY_LOCAL = re.compile(r"(?:^|[-_.+])(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply)(?:$|[-_.+])|"
                             r"^(?:mailer-daemon|bounces?|postmaster)(?:$|[-_.+])", re.I)


# Platforms that send only lists and campaigns. Not the relays that also carry one-to-one
# mail (SendGrid, Amazon SES, HubSpot).
_LIST_PLATFORM = re.compile(
    r"(?:^|\.)(?:substack\.com|mailchimp\.com|mcsv\.net|actblue\.com|ngpvan\.com|e2ma\.net|constantcontact\.com|"
    r"campaign-archive\.com|beehiiv\.com|convertkit\.com|klaviyo(?:mail)?\.com|ccsend\.com|mktomail\.com|"
    r"exacttarget\.com)$|(?:^|\.)navigate[\w-]*\.|(?:^|\.)(?:lists?|listserv|mailman|bulk)\.[\w-]+\.", re.I)


def list_platform(address: str) -> bool:
    """The address is on a platform that sends only lists and campaigns ("Vanessa via Navigate")."""
    _local, sep, domain = (address or "").strip().casefold().partition("@")
    return bool(sep and domain and _LIST_PLATFORM.search(domain))


def list_mailbox(address: str) -> bool:
    """The mailbox itself is a machine's or a list's (newsletter@, notifications@,
    alerts@, marketing@, no-reply@): no person writes from one."""
    local, sep, _domain = (address or "").strip().casefold().partition("@")
    return bool(sep and local and (_BULK_LOCAL.match(local) or _NO_REPLY_LOCAL.search(local)))


def no_reply_mailbox(address: str) -> bool:
    """The address is a no-reply mailbox: no person writes from one."""
    local, sep, _domain = (address or "").strip().casefold().partition("@")
    return bool(sep and local and _NO_REPLY_LOCAL.search(local))


_BRAND_TAIL = re.compile(r"(?:deals|offers|rewards|store|shop|news|team|support|official|inc|co)$")


def brand_mailbox(name: str, address: str) -> bool:
    """A company writing as itself from its mailing host: the mailbox, the domain and the
    display name are one word ("Pixel Barn" <pixelbarn@email.pixelbarn.com>), but for a
    sales word after the name ("Pixel Barn Deals"). It stops a drafted reply and, as one
    more fact about the sender, never hides mail: the same address sends bills."""
    local, sep, domain = (address or "").strip().casefold().partition("@")
    if not sep or not (_ROLE_PLATFORM.search(domain) or _BULK_PLATFORM.search(domain)) or domain.endswith(".gov"):
        return False
    squash = lambda s: re.sub(r"[^a-z0-9]", "", str(s or "").casefold())
    mailbox = squash(local)
    return bool(len(mailbox) >= 3 and mailbox in {squash(label) for label in domain.split(".")[1:-1]}
                and _BRAND_TAIL.sub("", squash(name)) == mailbox)


def bulk_sender(name: str, address: str) -> bool:
    """An automated sender by itself: a no-reply-style mailbox, a mailing-list
    platform, or a list's own name ("Campus Newsletter"). A brand's domain or a
    role mailbox alone is not one (bulk_sender_hint)."""
    address = (address or "").strip().casefold()
    local, _, domain = address.partition("@")
    if local and _BULK_LOCAL.match(local):
        return True
    if domain and (_BULK_DOMAIN.search(domain) or _BULK_PLATFORM.search(domain)):
        return True
    if name and _BULK_NAME.search(name):
        return True
    return False


def sender_signs(name: str, address: str) -> set[str]:
    """Which parts of a sender look like an organization's or a machine's, each an
    independent sign: "sender_local" (a role or list mailbox), "sender_domain" (a
    list platform, a brand's or an agency's domain, a sending host), "sender_name"
    (a list's or a role's display name). One part alone is a hint, not bulk."""
    address = (address or "").strip().casefold()
    local, _, domain = address.partition("@")
    signs = set()
    if local and (_BULK_LOCAL.match(local) or _ROLE_LOCAL.match(local)):
        signs.add("sender_local")
    if domain and (_BULK_DOMAIN.search(domain) or _BULK_PLATFORM.search(domain) or _BRAND_DOMAIN.search(domain)
                   or _ROLE_PLATFORM.search(domain)):
        signs.add("sender_domain")
    if name and (_BULK_NAME.search(name) or _ROLE_NAME.search(name)):
        signs.add("sender_name")
    return signs


def bulk_sender_hint(name: str, address: str) -> bool:
    """bulk_sender, or a weaker sign that it may be an organization: a role
    mailbox (support@, info@, billing@), a brand's or an agency's domain, a
    company mail host, a role in the display name. Counts toward bulk only
    together with another sign (sources.bulk_mail)."""
    if bulk_sender(name, address):
        return True
    address = (address or "").strip().casefold()
    local, _, domain = address.partition("@")
    if local and _ROLE_LOCAL.match(local):
        return True
    if domain and (_BRAND_DOMAIN.search(domain) or _ROLE_PLATFORM.search(domain)):
        return True
    return bool(name and _ROLE_NAME.search(name))


# --- who can be answered --------------------------------------------------------------
# One deterministic backstop for every place a reply is implied (a thread's
# needs_reply and "reply" attention, a "Reply to …" to-do, a reply card or draft,
# the waiting list): the local model is small and will keep proposing replies to
# newsletters, no-reply mail and short codes, so code decides. Pure: no I/O.

# A mailbox nobody reads, by its own name: no-reply in any spelling (also as a prefix,
# "donotreply-flights@", "noreplyalerts@"), a bounce or system mailbox, or a list's or a
# machine's sending mailbox.
_UNANSWERED_LOCAL = re.compile(
    r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|mailer[-_.]?daemon|postmaster|bounces?)|"
    r"(?:^|[-_.+])(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply)(?:$|[-_.+])|"
    r"^(?:notifications?|notify|alerts?|newsletters?|marketing|digest|announce(?:ments?)?|promo(?:tions?)?|"
    r"campaigns?|mailer|automated|auto[-_.]?(?:mail|reply|confirm)|system)(?:$|[-_.+0-9])", re.I)
# A sales or welcome mailbox: answered by nobody when the mail is a promotion.
_SALES_LOCAL = re.compile(r"^(?:hello|hi|info|news|offers?|deals?|team|updates?|welcome|store|shop|members?|"
                          r"community|founders?|marketing|rewards?|events?)(?:$|[-_.+0-9])", re.I)
# The line a designed mailing opens with for a reader whose app blocks pictures: at the start
# of a line, and followed by nothing or by "view online". Its question mark asks the reader
# nothing, so it is never a request (gist) and never answered. It never hides mail: a person
# can write "Can't see the images? Let me know". Every gap is bounded, so it costs no time.
PICTURES_FOOTER = (r"(?:(?<=\n)|(?<![\s\S]))[ \t]{0,4}(?:unable to|can(?:'|’)?t|cannot|(?:having )?trouble) "
                   r"(?:see(?:ing)?|view(?:ing)?|load(?:ing)?) (?:the |these |this |our )?"
                   r"(?:images?|pictures|e-?mail|message|newsletter) ?\?"
                   r"(?:[ \t]{0,4}(?:click|view|tap|open|read it) |[ \t]{0,4}(?:\n|$))")
# A list's or a campaign's own footer, or a machine saying it is one.
_BULK_FOOTER = re.compile(
    r"\bunsubscribe\b|\bview (?:this (?:e-?mail|message) )?in (?:your |a |the )?browser\b|"
    r"\bmanage (?:your )?(?:e-?mail |subscription |notification )?preferences\b|\bupdate your preferences\b|"
    r"\byou(?:'|’)re receiving this\b|\byou are receiving this\b|"
    r"\bthis (?:is an |was an )?automated (?:message|e-?mail|reminder|notification)\b|"
    r"\b(?:an )?automated (?:message|e-?mail|reminder|notification)\b|"
    r"\bplease do not (?:reply|respond)\b|\bdo not reply to this\b|\bthis (?:mailbox|inbox|address) is not monitored\b|"
    r"\breplies to this (?:e-?mail|message|address) (?:are|will) not\b|" + PICTURES_FOOTER, re.I)
# Sales wording: a promotion or a welcome offer, whoever signs it.
_PROMO_WORDS = re.compile(
    r"\b\d{1,2}\s?% off\b|\bshop now\b|\bnew arrivals\b|\blimited[- ]time (?:offer|deal|only)\b|"
    r"\bpromo(?:tion(?:al)?)? code\b|\bcoupon code\b|\bwelcome offer\b|\bexclusive (?:offer|deal)\b|\bflash sale\b|"
    r"\bsale ends\b|\bclaim your (?:offer|discount|reward|deal)\b|\bspecial offer\b", re.I)
# A survey or reminder an office's system sends: "Reminder: course feedback survey closes Friday".
_SYSTEM_NOTICE = re.compile(r"^\s*(?:reminder|final reminder|last chance|action required)\s*:|"
                            r"\b(?:course (?:feedback|evaluation)|feedback survey|evaluation survey|survey closes)\b",
                            re.I)
# What an office's SYSTEM sends, never a person in that office: a survey, an evaluation, a
# feedback form. "Reminder: bring your signed form Thursday" from an advising office is a person.
_SURVEY_WORDS = re.compile(r"\b(?:survey|questionnaire|course (?:feedback|evaluation)|evaluations?|feedback form|"
                           r"poll)\b", re.I)


def _mail_parts(address: str) -> tuple[str, str]:
    local, sep, domain = (address or "").strip().strip("<>").casefold().rpartition("@")
    return (local, domain) if sep else ("", "")


def unanswered_mailbox(address: str) -> bool:
    """The address is one nobody answers from: no-reply in any spelling, a bounce
    or system mailbox, or a list's or a machine's own (notifications@, newsletter@)."""
    local, domain = _mail_parts(address)
    return bool(local and (_UNANSWERED_LOCAL.search(local) or _NO_REPLY_LOCAL.search(local)
                           or (domain and (_LIST_PLATFORM.search(domain) or _BULK_DOMAIN.search(domain)))))


def promotional(who: str, address: str, text: str = "", *, list_header: bool = False) -> bool:
    """Marketing or a newsletter: a list footer ("Unsubscribe", "View in browser") or
    sales wording ("20% off your first wash"), counted only with a second sign: the
    sender reads as a role's or a list's (sender_signs: a role or list mailbox, a
    list's or a role's display name; never the domain alone), the mail carries a List-Unsubscribe
    header (`list_header`), or two distinct footer or sales phrases. One phrase alone
    is a person's mail with a footer, or "20% off at the bakery, want to go?"."""
    text = str(text or "")
    phrases = {re.sub(r"\s+", " ", m.group(0).casefold()) for m in _BULK_FOOTER.finditer(text)} | \
        {re.sub(r"\s+", " ", m.group(0).casefold()) for m in _PROMO_WORDS.finditer(text)}
    if not phrases:
        return False
    # "sender_domain" is left out: a brand's or an agency's (.gov) domain is where people
    # write from too, so with one footer line it is not enough.
    return bool(list_header or len(phrases) >= 2
                or sender_signs(str(who or ""), str(address or "")) - {"sender_domain"})


def automated_sender(who: str, address: str, text: str = "", *, list_header: bool = False) -> bool:
    """Mail no reply should go to: an unanswered mailbox (unanswered_mailbox), a
    newsletter's or a campaign's mail (promotional), a sales mailbox's mass mail
    (hello@, offers@ with a list's name), or an office system's survey or reminder
    ("Reminder: … survey closes Friday" from a role mailbox). `text` is the subject
    and the message's own words. Pure: the one check every reply path uses."""
    address = str(address or "")
    who = str(who or "")
    if unanswered_mailbox(address) or promotional(who, address, text, list_header=list_header):
        return True
    text = str(text or "")
    local, _domain = _mail_parts(address)
    role = bool(local and (_SALES_LOCAL.match(local) or _ROLE_LOCAL.match(local)))
    # An office's reminder is a person's unless something marks it as a system's: a
    # list's name on a role mailbox, or a survey's or an evaluation's own wording.
    survey = bool(_SYSTEM_NOTICE.search(text) and _SURVEY_WORDS.search(text))
    if role and (bulk_sender(who, "") or survey):
        return True
    return bool(survey and (_ROLE_NAME.search(who) or list_header))


# A text sender that is no person: a short code (3–8 digits, no "+"), or an
# alphanumeric sender id ("BANKCO", "VERIFY") with no phone number or address.
_SHORT_CODE = re.compile(r"^\s*\d{3,8}\s*$")
_SENDER_ID = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9][A-Za-z0-9 ._&-]{1,10}$")
_PHONE_HANDLE = re.compile(r"^\+?[\d() .-]{9,}$")
# A service's own text: a code, an opt-out line, a delivery or an account notice.
_AUTOMATED_TEXT = re.compile(
    r"\breply\s+(?:stop|help|y(?:es)?\s*(?:or|/)\s*n(?:o)?)\b|\btext\s+stop\b|\bstop to (?:end|opt|cancel|unsubscribe)\b|"
    r"\bopt[ -]?out\b|\bunsubscribe\b|\bmsg\s*&\s*data\b|\bmsg & data rates\b|"
    r"\b(?:verification|security|confirmation|login|sign[- ]in|one[- ]time|access|auth(?:entication)?) (?:code|passcode)\b|"
    r"\bis your (?:\w+ )?(?:code|passcode|otp)\b|\bdo not share (?:this|your) code\b|\botp\b|"
    r"\b(?:your )?(?:package|parcel|order|shipment|delivery)\b[^.!?\n]{0,40}\b(?:shipped|delivered|out for delivery|"
    r"on its way|arriving|is ready|was cancell?ed)\b|\btrack(?:ing)? (?:your|number|it)\b|"
    r"\b(?:your )?(?:card|account) ending (?:in )?\d{2,4}\b|\bavailable balance\b|\bpayment (?:of|received|due)\b|"
    r"\bthis is an automated\b|\bdo not reply\b", re.I)


def short_code(handle: str) -> bool:
    """A sender that is no person's phone: a 3–8 digit short code, or an
    alphanumeric sender id with no phone number or address in it."""
    handle = str(handle or "").strip()
    if not handle or "@" in handle or _PHONE_HANDLE.match(handle):
        return False
    if _SHORT_CODE.match(handle):
        return True
    return bool(_SENDER_ID.match(handle) and not re.search(r"\s", handle) and handle.upper() == handle
                and any(c.isalpha() for c in handle))


def automated_text(text: str) -> bool:
    """A text a service sent: a code, a "Reply STOP" line, a delivery, card or account notice."""
    return bool(_AUTOMATED_TEXT.search(str(text or "")))


def _item_address(item: dict) -> str:
    ref = item.get("ref") if isinstance(item.get("ref"), dict) else {}
    return str(item.get("sender_address") or ref.get("to") or "")


# Signs that settle it alone. A footer or sales wording ("footer", "promo") counts only
# beside another sign of mass mail (promotional): a mentor's mail can carry a footer.
_ANSWER_BLOCKING_SIGNS = frozenset({"list_header", "no_reply", "list_mailbox", "list_platform", "notice", "esp",
                                     "unsubscribe", "promotions", "sender_brand"})
_CONTENT_SIGNS = frozenset({"footer", "promo"})
# Signs that stop a drafted reply and nothing else: offices, landlords and people on a mailing
# list also write with an unsubscribe option, and a company's own address also sends bills.
REPLY_ONLY_SIGNS = frozenset({"unsubscribe", "sender_brand"})


def only_reply_blocked(item: dict) -> bool:
    """Mail Harbor may not answer (no_reply_expected) for nothing but a REPLY_ONLY_SIGNS sign.
    What it asks of the user still counts: its to-do, its thread and its place in the cap."""
    if not isinstance(item, dict) or item.get("source") != "mail" or not no_reply_expected(item):
        return False
    signs = [sign for sign in item.get("bulk_signs") or () if sign not in REPLY_ONLY_SIGNS]
    return not no_reply_expected({**item, "bulk_signs": signs})


def no_reply_expected(item: dict) -> bool:
    """Nothing in this mail or text item may be answered by Harbor: no needs_reply,
    no "reply" attention, no "Reply to …" to-do, no reply card or draft. True for an
    automated or promotional sender, a short code, a service's text, a critical alert,
    and any item marked not a person. A real person's mail or text (a contact, a full
    phone number, a person's address) is untouched."""
    if not isinstance(item, dict):
        return False
    source = item.get("source")
    if source not in ("mail", "messages"):
        return False
    if item.get("automated") or item.get("critical") or item.get("person") is False:
        return True
    if source == "messages":
        if item.get("group"):
            return False
        ref = item.get("ref") if isinstance(item.get("ref"), dict) else {}
        # The chat's literal handle may be a sender id ("BANKCO"); a label (a contact's
        # name, which may be "MOM") counts only as digits.
        if short_code(str(item.get("handle") or "")):
            return True
        if any(_SHORT_CODE.match(str(h or "")) for h in (ref.get("conversation"), item.get("title")) if h):
            return True
        lines = [str(line) for line in (item.get("pending") or item.get("lines") or [])[-3:]]
        return bool(lines) and all(automated_text(line) for line in lines)
    address = _item_address(item)
    if unanswered_mailbox(address):
        return True
    if item.get("user_wrote"):
        return False                     # the user is in this conversation with them
    signs = set(item.get("bulk_signs") or ())
    if signs & _ANSWER_BLOCKING_SIGNS:
        return True
    # The domain alone is no second sign: a person at an agency's or a big brand's address
    # whose mail carries one footer line is still a person.
    if signs & _CONTENT_SIGNS and signs - _CONTENT_SIGNS - {"not_addressed", "sender_domain"}:
        return True                      # a footer or sales words, and the sender reads as a list's or a role's
    if _CONTENT_SIGNS <= signs:
        return True                      # a list footer and sales wording together
    words = "\n".join(str(item.get(k) or "") for k in ("title", "text"))
    return automated_sender(str(item.get("who") or ""), address, words, list_header="list_header" in signs)


# A display name that is clearly a person's: two or three capitalised name words.
# Letters with their accents ("José", "Nguyễn"), and "O'Brien".
_NAME_WORD = rf"(?:[{UPPER}]['’])?[{UPPER}](?![A-Z])[{LETTER}][{LETTER}'’-]*"
_PERSON_NAME = re.compile(rf"^{_NAME_WORD}(?: [{UPPER}]\.?)?(?: {_NAME_WORD}){{1,2}}$")
_NOT_A_FIRST_NAME = frozenset(
    "one the a an my your our their this that team get go hello hi hey new best top all daily weekly monthly "
    "good great happy smart quick easy fresh green blue red first next just only free shop store club "
    "campus city state united american national global open little big tap two three".split())


def reply_name(who: str) -> str:
    """The name a "Reply to …" title or button uses: a person's first name when the
    display name is clearly a person's ("Dana Reyes" -> "Dana"), else the whole name
    ("One Tap Away", "Acme Rewards Team"), so a brand is never cut to its first word."""
    who = " ".join(str(who or "").split())
    if not who:
        return ""
    first = who.split(" ", 1)[0]
    if " " not in who:
        return who
    if _PERSON_NAME.match(who) and first.casefold() not in _NOT_A_FIRST_NAME and not _ROLE_NAME.search(who) \
            and not _BULK_NAME.search(who):
        return first
    return who


# Two sentences run together where a reader dropped a paragraph break ("instructors.You
# can"): a lowercase word of two or more letters, a full stop (or ! ?), then a capitalised
# word. Never inside a link, an address or a path (the token is checked), and never an
# abbreviation ("e.g.", "Mr.Smith"), a decimal ("3.5") or a file name ("report.pdf").
_RUN_ON = re.compile(r"(?<=[a-z]{2})([.!?])(?=[A-Z][a-z])")
_LINKISH = re.compile(r"://|@|^www\.|/", re.I)


def mend_run_on(text: str) -> str:
    """`text` with a space put back between sentences a mail reader joined. Upstream
    (Mail's cached text) drops the break between two paragraphs; this repairs only
    that shape, at display time, token by token."""
    text = str(text or "")
    if not _RUN_ON.search(text):
        return text
    out = []
    for token in re.split(r"(\s+)", text):
        out.append(token if not token or token.isspace() or _LINKISH.search(token)
                   else _RUN_ON.sub(r"\1 ", token))
    return "".join(out)

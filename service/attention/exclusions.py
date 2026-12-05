"""Promotional, automated and scam messages never alert (user decision P3).

A false alert from one of these is the failure the user named, so this screen runs
BEFORE any time is read, and errs toward excluding. The cost of the opposite
error is bounded: a real invitation caught by a pattern here is still on the
user's screen as a normal message; it just does not interrupt them.

Rules are plain data so they can be audited and extended from the labelled
`promo`/`scam` examples. They are heuristics, not a classifier, and they make no
claim about truth; they only decide "must not interrupt".
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit

from service.attention.corpus import Item

_LINK = re.compile(r"https?://|\bwww\.|\b[\w-]+\.(?:com|net|org|co|io|xyz|top|info|club|online|site|link|ly)\b", re.I)
_SHORTENER = re.compile(r"\b(?:bit\.ly|tinyurl\.com|t\.co|goo\.gl|ow\.ly|is\.gd|cutt\.ly|rb\.gy)/", re.I)

_PROMO = re.compile(
    r"\b(?:reply\s+stop|text\s+stop|stop\s+to\s+(?:opt|unsubscribe|end)|msg\s*&\s*data\s+rates|"
    r"opt[\s-]*out|unsubscribe|\d{1,3}\s*%\s*off|limited[\s-]time|promo\s*code|coupon|"
    r"free\s+shipping|shop\s+now|flash\s+sale|sale\s+ends|exclusive\s+offer|"
    r"use\s+code|bogo|new\s+arrivals|order\s+now|deal\s+of\s+the\s+day|"
    r"digest|newsletter|view\s+in\s+browser)\b", re.I)

_SCAM_PHRASES = re.compile(
    r"\b(?:gift\s*cards?|bitcoin|crypto(?:currency)?|wire\s+transfer|western\s+union|"
    r"act\s+now|final\s+notice|your\s+account\s+(?:has\s+been|is)\s+(?:suspended|locked|compromised|on\s+hold)|"
    r"unusual\s+(?:activity|sign[\s-]?in)|verify\s+your\s+(?:account|identity|address|payment|information)|"
    r"confirm\s+your\s+(?:account|identity|payment|details)|unpaid\s+(?:toll|balance|invoice)|"
    r"toll\s+(?:fee|violation|balance)|package\s+(?:is\s+)?(?:on\s+hold|held|undeliverable|returned)|"
    r"delivery\s+(?:attempt|fee|failed)|you(?:'ve|\s+have)\s+won|claim\s+your\s+(?:prize|reward|refund)|"
    r"irs|social\s+security\s+number|arrest\s+warrant)\b", re.I)

_AUTOMATED_ADDRESS = re.compile(
    r"(?:^|[._-])(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|newsletter|news|promo|promotions?|"
    r"deals?|offers?|marketing|notifications?|alerts?|updates?|mailer|digest|billing|receipts?)(?:[._-]|@)", re.I)
_SHORTCODE = re.compile(r"^\+?\d{4,6}$")
# A phone number or an email address in the text. Plans between friends do not usually carry
# one, and a lure ("call 800-... at 3pm") does. Together with links this closes the cheapest
# way for a stranger in a group chat to put their words in the user's Reminders.
# Ten or more digits, however they are separated, with no "/" or ":" inside (so dates and clock
# times are not numbers): (800)555-0100, 800-5550100, 8005550100, +44 20 7946 0958, 800-555-0100
# with en dashes, underscores or commas. Conservative on purpose: it also refuses ten-digit order
# numbers and space-separated timestamps ("2026 09 25 19 30"). A letter O written for a zero
# ("8OO...") and spelled-out numbers are NOT caught.
_DIGIT_RUN = re.compile(r"\+?\d[\d\s().,_\-‐-―−]{8,}\d")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
# Links to map pins and meeting rooms are ordinary in real plans ("meet at the park <pin>").
# They are judged by their parsed HOST, never by a regex over the whole URL: a lookalike such as
# maps.apple.com.evil.com or maps.apple.com@evil.com must not pass because it starts right.
_SCHEMED = re.compile(r"https?://[^\s<>\"']+", re.I)
# Any dotted name that ends in a 2-24 letter label is treated as a domain, so uncommon endings
# (.ru, .biz, .shop, .de) get no pass. Conservative: it also refuses file names ("notes.pdf"),
# "dr.smith" and a sentence run together ("ok.thanks"), which cost a reminder and nothing else.
_BARE = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,24}\b(?:/\S*)?", re.I)
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
# Written-out dots used to dodge a link filter: evil[.]com, evil(.)com, evil[dot]com.
_DEFANGED_DOT = re.compile(r"\s*[\[({]\s*(?:\.|dot)\s*[\])}]\s*", re.I)
_SAFE_HOSTS = frozenset({"maps.apple.com", "maps.app.goo.gl", "meet.google.com",
                         "teams.microsoft.com", "facetime.apple.com"})
# The domain itself and any subdomain. Meeting links on zoom.us are always safe. So is the
# domain of an account the user owns (a school or workplace): deadline texts name its
# portals (canvas.<school>), and nobody outside it can register a subdomain of it. Those
# come from the user's own linked addresses at run time, never from a constant here.
_SAFE_SUFFIXES = ("zoom.us",)
# Public mail providers: anyone can hold an address there, so their domains prove nothing.
_PUBLIC_MAIL = frozenset({
    "gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "outlook.com", "hotmail.com",
    "live.com", "msn.com", "yahoo.com", "ymail.com", "aol.com", "proton.me", "protonmail.com", "pm.me",
    "gmx.com", "zoho.com", "fastmail.com", "hey.com", "yandex.com", "mail.com"})
_OWN_TTL_S = 300.0
_own_cache: tuple[float, tuple[str, ...]] | None = None


def _own_account_suffixes() -> tuple[str, ...]:
    """Registrable domains (last two labels) of the user's own non-public mail accounts,
    from the Mail sync's identity list. Cached for five minutes; empty when unknown."""
    global _own_cache
    now = time.monotonic()
    if _own_cache is not None and now - _own_cache[0] < _OWN_TTL_S:
        return _own_cache[1]
    try:
        from service.memory.identity import user_emails
        emails = user_emails()
    except Exception:  # noqa: BLE001 - identity is best-effort; unknown means "trust nothing extra"
        emails = []
    found = set()
    for address in emails:
        domain = str(address).rpartition("@")[2].strip().lower().rstrip(".")
        labels = [label for label in domain.split(".") if label]
        if len(labels) >= 2:
            registrable = ".".join(labels[-2:])
            if registrable not in _PUBLIC_MAIL:
                found.add(registrable)
    _own_cache = (now, tuple(sorted(found)))
    return _own_cache[1]


def _safe_url(url: str, own: tuple[str, ...] | None = None) -> bool:
    # A browser treats "\" as "/", strips tabs and newlines, and decodes %xx in the host, while
    # urlsplit does none of that, so a URL can mean two different hosts. Any such URL is refused
    # outright instead of being parsed one way and trusted.
    if "\\" in url or any(ord(c) < 33 or ord(c) > 126 for c in url):
        return False
    rest = url.split("://", 1)[1] if "://" in url else url
    if "%" in re.split(r"[/?#]", rest, maxsplit=1)[0]:
        return False
    try:
        parts = urlsplit(url if "://" in url else "https://" + url)
        host = (parts.hostname or "").lower()
        if "@" in parts.netloc or parts.username or parts.password or not host:
            return False
    except ValueError:
        return False
    if host in _SAFE_HOSTS or any(host == s or host.endswith("." + s)
                                  for s in _SAFE_SUFFIXES + (_own_account_suffixes() if own is None else own)):
        return True
    path = parts.path.lower()
    return (host in ("www.google.com", "google.com") and path.startswith("/maps")
            and ".." not in path and "%2e" not in path)


def contact_vector(text: str, *, own: tuple[str, ...] | None = None) -> bool:
    """True when the text carries a phone number, an email address or a link that is not a
    plain map pin or meeting room: a way for a stranger to point the user somewhere.
    `own` is the user's own account domains, read here when not given."""
    own = _own_account_suffixes() if own is None else own
    text = _DEFANGED_DOT.sub(".", text)
    if _EMAIL.search(text) or _SHORTENER.search(text) or _IPV4.search(text):
        return True
    if any(not _safe_url(m.group(), own) for m in _SCHEMED.finditer(text)):
        return True
    rest = _SCHEMED.sub(" ", text)
    if any(not _safe_url(m.group(), own) for m in _BARE.finditer(rest)):
        return True
    return any(len(re.sub(r"\D", "", m.group())) >= 10 for m in _DIGIT_RUN.finditer(text))


# Verdicts already reached, by everything screen() reads: a digest of the text (never the
# text itself), the sender, conversation, source, contact_ok and the user's own account
# domains. Every Needs-you read and attention pass screens the same cached mail and
# messages again (~0.2 ms of regex each); a verdict depends on nothing else, so a repeat
# is answered from here. Bounded, oldest first out.
_VERDICTS_MAX = 4096
_verdicts: OrderedDict[tuple, str | None] = OrderedDict()
_verdicts_lock = threading.Lock()


def screen(item: Item, *, contact_ok: bool = False) -> str | None:
    """Why this must not interrupt the user ("promo" | "scam" | "contact_vector" | "automated"),
    or None. `contact_ok` skips only the contact-vector check, for a caller that never acts on
    the message by itself (a preview the person adds with a tap); every other reason stands."""
    text = item.text or ""
    own = _own_account_suffixes()   # read once: the verdict is reached with the domains in its key
    key = (hashlib.blake2b(text.encode("utf-8", "surrogatepass"), digest_size=16).digest(), len(text),
           item.source, item.sender or "", item.conversation or "", bool(contact_ok),
           own, _rules())
    with _verdicts_lock:
        if key in _verdicts:
            _verdicts.move_to_end(key)
            return _verdicts[key]
    verdict = _screen(item, text, contact_ok, own)
    with _verdicts_lock:
        _verdicts[key] = verdict
        while len(_verdicts) > _VERDICTS_MAX:
            _verdicts.popitem(last=False)
    return verdict


def _screen(item: Item, text: str, contact_ok: bool, own: tuple[str, ...]) -> str | None:
    if _SCAM_PHRASES.search(text) and (_LINK.search(text) or _SHORTENER.search(text)):
        return "scam"
    if _SHORTENER.search(text) and re.search(r"\b(?:verify|confirm|claim|urgent|suspend|locked|payment)\b", text, re.I):
        return "scam"
    if _SCAM_PHRASES.search(text) and re.search(r"\b(?:urgent|immediately|within\s+\d+\s*(?:hours?|minutes?)|act\s+now)\b", text, re.I):
        return "scam"
    if _PROMO.search(text):
        return "promo"
    if not contact_ok and contact_vector(text, own=own):
        return "contact_vector"
    if item.source == "messages" and _SHORTCODE.match(re.sub(r"[\s()-]", "", item.sender or "")):
        return "automated"
    if item.source == "mail" and _AUTOMATED_ADDRESS.search(item.conversation or ""):
        return "automated"
    return None


# The rules a cached verdict was reached under: a test or a later edit that swaps one of
# them (a pattern, the safe hosts) never gets an answer reached under the old one.
def _rules() -> tuple:
    return (_LINK, _SHORTENER, _PROMO, _SCAM_PHRASES, _AUTOMATED_ADDRESS, _SHORTCODE, _DIGIT_RUN, _EMAIL,
            _SCHEMED, _BARE, _IPV4, _DEFANGED_DOT, _SAFE_HOSTS, _SAFE_SUFFIXES, contact_vector, _safe_url)

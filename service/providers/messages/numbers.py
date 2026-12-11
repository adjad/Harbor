"""Phone numbers: canonical() for matching people, dialable() for sending.

IMPORTANT: dialable() only removes spacing and punctuation. It never adds or guesses a
country code, so a text goes to the number the person approved or to nobody.
"""
from __future__ import annotations

import os
import re

_SPACING = re.compile(r"[\s().\-/‐-― ‎‏‪-‮⁦-⁩]")


def region() -> str:
    """The two-letter country the computer is set to, or ""."""
    for name in ("LC_ALL", "LC_TELEPHONE", "LANG"):
        if found := re.match(r"[a-z]{2,3}_([A-Z]{2})\b", os.environ.get(name, "")):
            return found[1]
    return ""


def canonical(raw: str, country: str | None = None) -> str:
    """One form for every way a number is written: +15550100199. A short code stays as its
    digits, an email address is lower-cased and a name ("BANK") is left as it is."""
    text = (raw or "").strip()
    if "@" in text:
        return text.lower()
    compact = _SPACING.sub("", text)
    if not re.fullmatch(r"\+?[0-9]+", compact):
        return text
    if compact.startswith("+"):
        return compact
    if len(compact) <= 6:
        return compact
    if compact.startswith("00"):
        return "+" + compact[2:]
    country = region() if country is None else country
    if country:
        try:
            import phonenumbers
            parsed = phonenumbers.parse(compact, country)
            if phonenumbers.is_valid_number(parsed):
                return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        except Exception:  # noqa: BLE001 - not a number there, or no library: as written
            pass
    return compact


def dialable(raw: str) -> str:
    """The number as KDE Connect is given it. Raises ValueError, with a sentence, for
    anything that isn't plainly one phone number."""
    raw = raw.strip() if isinstance(raw, str) else ""
    # "555-0123/0188" and two lines are two numbers, and the "(0)" of "+44 (0)77..." is not
    # dialled after the country code. Joining the digits would make some other number.
    if re.search(r"[/\n\r\t\v\f\x85\u2028\u2029]", raw) or (raw.startswith("+") and re.search(r"\(\s*0\s*\)", raw)):
        raise ValueError("Write the number as one full phone number, such as +15550100199.")
    compact = _SPACING.sub("", raw)
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}|[0-9]{3,15}", compact):
        raise ValueError("Texts from this computer go to phone numbers only.")
    return compact

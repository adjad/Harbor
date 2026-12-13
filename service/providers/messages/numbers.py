"""Phone numbers: canonical() for matching people, dialable() for sending.

IMPORTANT: dialable() only removes spacing and punctuation. It never adds or guesses a
country code, so a text goes to the number the person approved or to nobody.
"""
from __future__ import annotations

import os
import re

_SPACING = re.compile(r"[\s().\-/‐-― ‎‏‪-‮⁦-⁩]")


_ONE_NUMBER = "Write the number as one full phone number, such as +15550100199."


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
    # "555-0123/0188" and two lines are two numbers. Joining the digits makes some other one.
    if re.search(r"[/\n\r\t\v\f\x85\u2028\u2029]", raw):
        raise ValueError(_ONE_NUMBER)
    compact = _SPACING.sub("", raw)
    if not re.fullmatch(r"\+[1-9][0-9]{6,14}|[0-9]{3,15}", compact):
        raise ValueError("Texts from this computer go to phone numbers only.")
    # The same for two numbers with a space between them. A number this long has a country
    # code, so it starts with "+" or 0.
    if len(compact) > 12 and compact[0] not in "+0":
        raise ValueError(_ONE_NUMBER)
    if _undialled_zero(raw, compact):
        raise ValueError(_ONE_NUMBER)
    return compact


def _undialled_zero(raw: str, compact: str) -> bool:
    """Whether it has the "(0)" of "+44 (0)77...", which is not dialled after a country code."""
    if not compact.startswith(("+", "00")):
        return False
    if "(0" in re.sub(r"[^0-9+(]", "", raw).lstrip("("):
        return True
    number = compact if compact[0] == "+" else "+" + compact[2:]
    try:
        import phonenumbers
        parsed = phonenumbers.parse(number)
        # In some countries, such as Italy, the zero belongs: the library keeps it there.
        return (number.startswith(f"+{parsed.country_code}0")
                and phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164) != number)
    except Exception:  # noqa: BLE001 - no library, or it doesn't know the number: as written
        return False

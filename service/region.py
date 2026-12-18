"""The person's own country, for reading what they wrote or saved the local way.

A phone number saved without a country code, and a date written "3/4", mean different things
in different countries. The Mac app passes its region (HARBOR_REGION) when it starts the
service; elsewhere the process locale says it ("en_IN.UTF-8"). With neither, the region is ""
and the readings below fall back to the North American ones.
"""
from __future__ import annotations

import os
import re

# Country calling codes by region.
CALLING_CODES = {"US": "1", "CA": "1", "GB": "44", "IE": "353", "AU": "61", "NZ": "64", "IN": "91", "DE": "49",
                 "FR": "33", "ES": "34", "IT": "39", "NL": "31", "SE": "46", "NO": "47", "DK": "45", "CH": "41",
                 "AT": "43", "BE": "32", "PT": "351", "BR": "55", "MX": "52", "JP": "81", "KR": "82", "SG": "65",
                 "HK": "852", "CN": "86", "ZA": "27", "AE": "971", "IL": "972", "PL": "48", "FI": "358", "IS": "354",
                 "LU": "352", "GR": "30", "CZ": "420", "HU": "36", "RO": "40", "TR": "90", "UA": "380", "AR": "54",
                 "CL": "56", "CO": "57", "PH": "63", "ID": "62", "MY": "60", "TH": "66", "VN": "84", "TW": "886",
                 "SA": "966", "EG": "20", "NG": "234", "PK": "92", "SM": "378", "VA": "39"}
# Where a national number's leading 0 is part of the number, not a trunk prefix to drop:
# Italy and Vatican City (+39 06…), San Marino.
KEEPS_LEADING_ZERO = ("39", "378")
# National numbers longer than ten digits that can start with their own country code
# (Brazil's area code 55 is also +55), so a longer number is needed to prove the code is there.
_LONGEST_NATIONAL = {"55": 11, "86": 11, "49": 11, "43": 11, "62": 12}
MONTH_FIRST = frozenset({"US", "CA", "PH", "FM", "MH", "PW", "BZ"})
# Where weather is given in Fahrenheit, and where wind is given in miles per hour.
_FAHRENHEIT = frozenset({"US", "PR", "GU", "VI", "AS", "MP", "BS", "BZ", "KY", "PW", "FM", "MH", "LR"})
_MILES = _FAHRENHEIT | {"GB"}


def region() -> str:
    """The person's two-letter region, or "" when nothing says. What the app said is the
    answer even for a region Harbor has no table entry for: the locale of whatever shell
    started the service is never a better guess than the Mac's own."""
    said = (os.environ.get("HARBOR_REGION") or "").strip().upper()
    if said:
        return said
    for name in ("LC_ALL", "LC_CTYPE", "LANG"):
        found = (os.environ.get(name) or "").split(".")[0].split("@")[0].rpartition("_")[2].upper()
        if re.fullmatch(r"[A-Z]{2}", found) and found in CALLING_CODES:
            return found
    return ""


def calling_code() -> str:
    """The person's country calling code, or "" if unknown."""
    return CALLING_CODES.get(region(), "")


def _north_american(digits: str) -> bool:
    """Eleven digits written the North American way: 1, an area code and an exchange that
    each start 2-9. Not asked where a national number can itself be eleven digits."""
    return len(digits) == 11 and digits[0] == "1" and digits[1] in "23456789" and digits[4] in "23456789"


def phone_key(handle: str) -> str:
    """The key a phone number or address is matched by: an address in lower case, a phone's
    digits WITH its country code. A number saved without one is a number in the person's own
    country ("98765 43210" in India is 91 98765 43210, "07946 095812" in the UK is
    44 7946 095812); "1-415-555-0123" stays North American there. With the country unknown to everything, ten bare digits are read as
    North American. ContactsReader.normalizedHandle is the same rule; change both."""
    text = (handle or "").strip()
    if "@" in text:
        return text.lower()
    digits = "".join(c for c in text if c.isascii() and c.isdigit())
    if text.startswith("+"):
        return digits
    if text.startswith("00"):          # international call prefix: 0044… -> 44…
        return digits[2:]
    here = region()
    code = CALLING_CODES.get(here, "")
    if code == "1" or not here:
        return "1" + digits if len(digits) == 10 else digits
    if not code or len(digits) < 8:    # a country Harbor has no code for, or a short code
        return digits
    if digits.startswith("0"):
        return code + (digits if code in KEEPS_LEADING_ZERO else digits[1:])
    if _north_american(digits) and _LONGEST_NATIONAL.get(code, 10) < 11:
        return digits                  # "1-415-555-0123" saved abroad: a US or Canadian number
    if digits.startswith(code) and len(digits) > _LONGEST_NATIONAL.get(code, 10):
        return digits                  # already has its country code, only without the "+"
    return code + digits


def month_first() -> bool:
    """True when "3/4" is March 4 where the person is, and when nothing says where that is."""
    here = region()
    return not here or here in MONTH_FIRST


def fahrenheit() -> bool:
    """True where weather is given in °F, and when nothing says where the person is."""
    here = region()
    return not here or here in _FAHRENHEIT


def miles() -> bool:
    here = region()
    return not here or here in _MILES

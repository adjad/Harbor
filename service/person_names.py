"""What a person's name may be made of: letters of any script, not only A to Z.

"José", "Zoë", "Søren", "Nguyễn" and "प्रिया" are names. Digits, links, markup and line breaks
are not, so a value that passes is still only ever a name."""
from __future__ import annotations

import unicodedata


def is_name(text: str, *, joiners: str = " .'’-", most: int = 40) -> bool:
    text = text or ""
    return (0 < len(text) <= most and text[0].isalpha()
            and all(c.isalpha() or unicodedata.category(c) in ("Mn", "Mc") or c in joiners for c in text))


# Character classes for patterns that need them: Latin letters with their accents.
UPPER = "A-ZÀ-ÖØ-ÞĀ-ɏḀ-ỿ"
LETTER = "A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ"

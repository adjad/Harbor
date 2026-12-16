"""International domain names, kept exactly as the person saw them.

Python's own "idna" codec follows the 2003 rules, which turn one name into another: "faß.example"
becomes "fass.example", which somebody else can own. These are the 2008 rules, and a name that
doesn't come back as it went in is refused rather than changed.
"""
from __future__ import annotations

import idna


def to_ascii(domain: str) -> str:
    """The domain as servers take it. ASCII is returned as it is. UnicodeError when the name has no
    ASCII form that means exactly this name."""
    if domain.isascii():
        return domain
    shown = domain.lower()
    try:
        made = idna.encode(shown).decode("ascii")
        back = idna.decode(made)
    except (idna.IDNAError, UnicodeError):
        raise UnicodeError("not an international domain name") from None
    if back != shown:
        raise UnicodeError("the name would change")
    return made

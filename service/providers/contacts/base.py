"""What every contacts source is, and the handle rules they all share.

A source reads one place people are saved (Harbor's own folder, a CardDAV address book, a Google
account, a folder of .vcf files) into `Person` rows. A writable one can also add a card, a phone
number or an email address. Sources raise `ContactsError` only: its text is a short sentence of
Harbor's own, safe to show, and never holds a password, a token, a server's words or a card's text.
"""
from __future__ import annotations

import abc
import re
from dataclasses import dataclass, field


class ContactsError(RuntimeError):
    """A read or write that did not happen. `str(error)` is safe to show. `kind` is one of
    unreachable, signin_expired, forbidden, scope_missing, conflict, rate_limited, too_large,
    invalid, not_found, unsupported. `retry_after` is seconds, for rate_limited."""

    def __init__(self, message: str, kind: str = "unreachable", retry_after: float = 0.0):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


@dataclass
class Person:
    uid: str                                  # the source's own id for the card (never shown)
    source: str                               # ContactSource.id
    name: str                                 # how the person is shown
    given: str = ""
    middle: str = ""
    family: str = ""
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    nicknames: list[str] = field(default_factory=list)
    organization: str = ""
    birthday: str = ""                        # "MM-DD", the year is never kept
    relations: list[str] = field(default_factory=list)    # "Spouse: Anna Lee", or just the name
    writable: bool = False                    # this card can be edited where it is saved
    etag: str = ""                            # the version read, for a safe edit


class ContactSource(abc.ABC):
    """One place people are saved. `read` may be called from any event loop; a source keeps no
    loop-bound object between calls."""

    id = ""
    title = ""
    writable = False

    @abc.abstractmethod
    async def read(self) -> list[Person]:
        """Everyone in this source now. ContactsError when it can't be read."""

    async def create(self, name: str) -> Person:
        """A new card with this name and nothing else."""
        raise ContactsError("Harbor can't add contacts there.", "unsupported")

    async def add_phone(self, person: Person, value: str) -> None:
        raise ContactsError("Harbor can't edit contacts there.", "unsupported")

    async def add_email(self, person: Person, value: str) -> None:
        raise ContactsError("Harbor can't edit contacts there.", "unsupported")


# --- handles ------------------------------------------------------------------------------

def normalize_handle(handle: str) -> str:
    """The key a phone number or address is matched by: an address in lower case, a phone's
    digits with its country code (a bare ten-digit number is North American). The same rule as
    service/tools/imessage_tools._norm_handle and ContactsReader.normalizedHandle."""
    text = (handle or "").strip()
    if "@" in text:
        return text.lower()
    digits = "".join(c for c in text if c.isascii() and c.isdigit())
    if text.startswith("00"):
        digits = digits[2:]
    return "1" + digits if len(digits) == 10 else digits


_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")
_ADDRESS = re.compile(r"[^\s@<>,;:\"()\[\]\\\x00-\x1f\x7f]{1,64}@[^\s@<>,;:\"()\[\]\\/\x00-\x1f\x7f]{1,255}")


def clean_text(value, limit: int = 200) -> str:
    """One line of plain text: control characters (a line break included) become one space.
    A name read from a card can then never carry a second header line or a hidden command."""
    return _CONTROL.sub(" ", str(value or "")).strip()[:limit].strip()


def clean_address(value) -> str:
    """The address as given when it is one clean address, else ''."""
    text = str(value or "").strip()
    return text if _ADDRESS.fullmatch(text) and "." in text.rsplit("@", 1)[1].strip(".") else ""


def clean_phone(value) -> str:
    """The number as given when it looks like one (digits, + - . ( ) spaces, an extension), else ''."""
    text = " ".join(str(value or "").split())
    if not (3 <= len(text) <= 40) or not re.fullmatch(r"[0-9+\-.() xX#*;,]+", text):
        return ""
    return text if sum(c.isdigit() for c in text) >= 3 else ""


def same_person_key(person: Person) -> str:
    return " ".join(person.name.casefold().split())


async def read_body(response, limit: int) -> bytes:
    """A response's whole body, up to `limit` bytes. ContactsError when it is longer."""
    chunks, size = [], 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise ContactsError("The server sent more than Harbor will read.", "too_large")
        chunks.append(chunk)
    return b"".join(chunks)

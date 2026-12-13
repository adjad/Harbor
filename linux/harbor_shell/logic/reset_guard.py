"""The one check every file the Brief and Day keep goes through before writing.

After a reset the page that built a writer has ended (its context's `api.over`), and nothing from
before may go back into Harbor's erased home. A writer asks `may_write(keep)`; only an answer of
True writes. False, any other answer, or an error means not written (fail closed)."""
from __future__ import annotations

from typing import Callable


def may_write(keep: Callable[[], bool]) -> bool:
    """Whether `keep()` allows a write: True only when it answers True and doesn't raise."""
    try:
        return keep() is True
    except Exception:  # noqa: BLE001 - an answer that can't be read is "don't write"
        return False

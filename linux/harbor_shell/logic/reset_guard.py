"""The one check every file the Brief and Day keep goes through before writing.

After a reset the page that built a writer has ended (its context's `api.over`), and nothing from
before may go back into Harbor's erased home. A writer asks `may_write(keep)`; only an answer of
True writes. False, any other answer, or an error means not written (fail closed)."""
from __future__ import annotations

import os
import tempfile
from typing import Callable


def may_write(keep: Callable[[], bool]) -> bool:
    """Whether `keep()` allows a write: True only when it answers True and doesn't raise."""
    try:
        return keep() is True
    except Exception:  # noqa: BLE001 - an answer that can't be read is "don't write"
        return False


def replace_privately(path: str | os.PathLike[str], data: bytes) -> None:
    """Puts `data` in place of the file at `path`: owner-only from the first byte (a fresh mkstemp file,
    0600 and O_EXCL, so neither an old file nor a link is written through), then renamed over it, so a
    reader sees one whole file or the other. The folder must already be there: it is never created here,
    so a write that slips past a reset can't bring Harbor's erased home back. Errors propagate, and the
    temporary file is removed."""
    target = os.fspath(path)
    folder = os.path.dirname(target) or "."
    fd, temporary = tempfile.mkstemp(dir=folder, prefix="." + os.path.basename(target) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise

"""Writes a person's notes or report to the file they picked. Standard library only."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path


def file_name(title: str, fallback: str) -> str:
    """A name to offer in the save window: the title without what a file name can't hold."""
    name = " ".join(re.sub(r'[\x00-\x1f/\\:*?"<>|]+', " ", title).split()).strip(". ")[:80].strip()
    return f"{name or fallback}.md"


def save_text(path: str, text: str) -> None:
    """Raises OSError. The file is readable by this person only from its first byte, and it
    appears whole: a full disk leaves any earlier file as it was."""
    target = Path(path)
    handle, waiting = tempfile.mkstemp(prefix=".harbor-", dir=target.parent)    # made 0600
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(waiting, target)
    except BaseException:
        os.unlink(waiting)
        raise

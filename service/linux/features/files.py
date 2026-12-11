"""Finding and organizing the person's files."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
AREA = "files"


def tools() -> dict[str, str]:
    """Both tools always work: with no file index Harbor looks through the folders itself.
    organize_files asks for a confirmation card; whether one can be answered is the shell's part."""
    return {"find_files": "", "organize_files": ""}


def doctor() -> list[tuple[str, str, str]]:
    from service.linux.desktop import files
    try:
        name, sentence = files.search_backend()
    except Exception:  # noqa: BLE001 - a probe never takes the report down
        log.exception("the file search probe failed")
        return [("Finding files", "missing",
                 "Harbor couldn't check how it finds files. It will look through your folders itself.")]
    return [("Finding files", "ok", sentence), ("Organizing files", "ok", "Works on this desktop.")]

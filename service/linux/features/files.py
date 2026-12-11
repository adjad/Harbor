"""Finding and organizing the person's files."""
from __future__ import annotations

import logging

from service.linux.desktop.watch import Found, Watch

log = logging.getLogger(__name__)
AREA = "files"
TOOLS = {"find_files": (), "organize_files": ()}


def _look() -> Found:
    """Both tools always work: with no file index Harbor looks through the folders itself.
    organize_files asks for a confirmation card; whether one can be answered is the shell's part."""
    from service.linux.desktop import files
    try:
        finding = ("Finding files", "ok", files.search_backend()[1])
    except Exception:  # noqa: BLE001 - a probe never takes the report down
        log.exception("the file search probe failed")
        finding = ("Finding files", "limited",
                   "Harbor couldn't check for a file index. It will look through your folders itself.")
    return Found(tools(), [finding, ("Organizing files", "ok", "Works on this desktop.")])


watch = Watch(AREA, tuple(TOOLS), _look)
doctor = watch.rows


def tools() -> dict[str, str]:
    return dict.fromkeys(TOOLS, "")


def start(app) -> None:
    watch.start()

"""Study on Linux. Its page and its two Ask tools read and write what is saved on this
computer, so they work without a browser. Reading the open course pages belongs to the
browser extension's link (features/browser.py)."""
from __future__ import annotations

AREA = "study"
TOOLS = {"study_slides": (), "study_make": ()}


def tools() -> dict[str, str]:
    return dict.fromkeys(TOOLS, "")     # study_make says itself when Study has no key


def doctor() -> list[tuple[str, str, str]]:
    return []

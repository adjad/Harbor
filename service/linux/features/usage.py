"""The usage counts on Linux: they name "this computer". service/behavior may not ask which
system it is on, and the runtime that loads it may import little, so the name is set here."""
from __future__ import annotations

from typing import Any

AREA = "usage"
TOOLS = {}


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    return []


def start(_app: Any) -> None:
    from service.behavior import usage
    usage.HERE = "this computer"

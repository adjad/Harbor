"""``harbor doctor``: what works on this computer, what does not, and the command that adds it.

Runs on the system's python3 with the standard library. Two sources of rows:
this package's own probes (checks.py), and each area of the service, whose
``service/linux/features/<area>.py`` answers for itself through ``doctor()``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

OK, LIMITED, MISSING = "ok", "limited", "missing"


@dataclass(frozen=True)
class Row:
    group: str
    name: str
    state: str                          # OK, LIMITED or MISSING
    text: str
    wants: tuple[str, ...] = field(default=())   # programs or libraries that would fix it
    needed: bool = False                # Harbor cannot work at all without it

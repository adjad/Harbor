"""The Day: the week, what is on today, what is still to fit, and the evening check-in."""
from __future__ import annotations

from typing import Any

from .. import PageSpec


def build(ctx: Any) -> Any:
    from .view import DayPage

    return DayPage(ctx)


PAGE = PageSpec(id="day", title="Day", order=30, wide=True, build=build)

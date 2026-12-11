"""The Brief: what needs you today, with Ready for you, your emails and your lists."""
from __future__ import annotations

from typing import Any

from .. import PageSpec


def build(ctx: Any) -> Any:
    from .view import BriefPage

    return BriefPage(ctx)


PAGE = PageSpec(id="brief", title="Brief", order=20, wide=True, build=build)

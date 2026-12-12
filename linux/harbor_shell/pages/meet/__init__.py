"""Meet: record a meeting, then read its notes and follow-ups."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from ..settings.render import mount
    from .model import MeetModel
    return mount(ctx, MeetModel(ctx))


PAGE = PageSpec(id="meet", title="Meet", order=40, optional=True, max_height=0.6, scrolls=False, build=build)

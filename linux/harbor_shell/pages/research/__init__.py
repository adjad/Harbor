"""Research: ask a question, get a report with its sources."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from ..settings.render import mount
    from .model import ResearchModel
    return mount(ctx, ResearchModel(ctx))


PAGE = PageSpec(id="research", title="Research", order=70, tab=False, max_height=0.6, scrolls=False, build=build)

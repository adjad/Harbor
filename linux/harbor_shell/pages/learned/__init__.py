"""What Harbor has learned: read it, correct it, forget it."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from ..settings.render import mount
    from .model import LearnedModel
    return mount(ctx, LearnedModel(ctx))


PAGE = PageSpec(id="learned", title="What Harbor has learned", order=92, tab=False, max_height=0.6, scrolls=False, build=build)

"""Study: courses, questions, flashcards and review."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from ..settings.render import mount
    from .model import StudyModel
    return mount(ctx, StudyModel(ctx))


PAGE = PageSpec(id="study", title="Study", order=50, optional=True, max_height=0.5, scrolls=False, build=build)

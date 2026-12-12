"""Ideate: a place to think something through with Harbor."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from ..settings.render import mount
    from .model import IdeateModel
    return mount(ctx, IdeateModel(ctx))


PAGE = PageSpec(id="ideate", title="Ideate", order=60, optional=True, max_height=0.5, scrolls=False, build=build)

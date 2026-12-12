"""First-run setup. Opens by itself until it is finished; Settings can open it again."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from ..settings.render import mount
    from .model import SetupModel
    return mount(ctx, SetupModel(ctx))


PAGE = PageSpec(id="setup", title="Set up Harbor", order=95, tab=False, max_height=0.6, scrolls=False, build=build)

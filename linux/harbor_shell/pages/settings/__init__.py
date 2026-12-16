"""Settings: General, Brief, Models, Privacy and Advanced."""
from __future__ import annotations

from .. import PageSpec


def build(ctx):
    from .render import mount
    from .model import SettingsModel
    return mount(ctx, SettingsModel(ctx))


PAGE = PageSpec(id="settings", title="Settings", order=91, tab=False, max_height=0.6, scrolls=False, build=build)

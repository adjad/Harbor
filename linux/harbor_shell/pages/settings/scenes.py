"""Helps the pages' preview.py files. These pages scroll inside themselves, so the preview's
window must be told how tall the page wants to be once its data is in."""
from __future__ import annotations

from typing import Any, Callable


def whole(scenes: dict[str, Callable], tallest: int = 2200) -> dict[str, Callable]:
    """The same scenes, each drawn at the page's full height."""
    return {name: _fitted(scene, tallest) for name, scene in scenes.items()}


def short(scene: Callable, height: int = 520) -> Callable:
    """The scene on a small screen, where the page has to scroll."""
    return _fitted(scene, height)


def _fitted(scene: Callable, tallest: int) -> Callable:
    def run(ctx: Any) -> Callable:
        then = scene(ctx)

        def after(page: Any) -> None:
            if callable(then):
                then(page)
            if hasattr(page, "fit"):            # a test has only the model
                page.fit(tallest)
        return after
    return run

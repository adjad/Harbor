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
            if hasattr(page, "get_root"):       # a test has only the model
                _fit(page, tallest)
        return after
    return run


def _fit(page: Any, tallest: int) -> None:
    """Makes the window as tall as the whole page, up to `tallest`."""
    from gi.repository import Gtk

    from harbor_shell.kit.shot import settle

    def wanted() -> int:
        return window.get_child().measure(Gtk.Orientation.VERTICAL, window.get_width())[1]
    page.draw()
    window = page.get_root()
    at_once = wanted()                  # what the card sees: it measures before the next frame
    settle()
    height = wanted()
    if at_once != height:
        print(f"pages: {window.get_title()} asked for {at_once}, then {height}", flush=True)
    window.set_default_size(window.get_width(), min(tallest, height))

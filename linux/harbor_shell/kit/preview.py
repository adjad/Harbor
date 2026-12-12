"""Draws pages with invented data and saves pictures of them.

    python3 -m harbor_shell.kit.preview --out shots          every page that has scenes, and the kit
    python3 -m harbor_shell.kit.preview day settings          only these, shown in a window
    python3 -m harbor_shell.kit.preview day --out shots --wide --text-size 1.3 --contrast

A page gets pictures by having `pages/<id>/preview.py` with

    SCENES = {"busy": busy, "empty": empty}

where each function takes a FakeContext, queues its replies (`ctx.api.reply(...)`) and may
return the arguments the page is opened with. It may also return a function: that runs with the
page's widget after the first draw, to press something before the picture is taken.
"""
from __future__ import annotations

import argparse
import importlib
import sys
import traceback
from pathlib import Path

from ..pages import PageSpec, discover
from . import tokens


def page_scenes(page: PageSpec) -> dict:
    name = f"{__package__.rpartition('.')[0]}.pages.{page.id}.preview"
    try:
        return dict(importlib.import_module(name).SCENES)
    except ModuleNotFoundError as missing:
        if missing.name == name:
            return {}
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harbor_shell.kit.preview")
    parser.add_argument("names", nargs="*", help="page ids, or gallery (default: all)")
    parser.add_argument("--out", type=Path, help="save PNGs here instead of showing a window")
    parser.add_argument("--wide", action="store_true")
    parser.add_argument("--text-size", type=float, default=1.0)
    parser.add_argument("--contrast", action="store_true")
    parser.add_argument("--scale", type=float, default=2.0)
    parser.add_argument("--suffix", default="")
    options = parser.parse_args(argv)

    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import GLib, Gtk

    from . import gallery, shot, theme, widgets
    from .fake import FakeContext

    if not Gtk.init_check():
        print("preview: no display", file=sys.stderr)
        return 2
    look = theme.install(portal=False)
    # Pictures are of the page at rest, so nothing is caught half way through moving.
    look.set(text_size=options.text_size, contrast=options.contrast, reduced_motion=options.out is not None)

    pages, problems = discover()
    known = {page.id: page for page in pages}
    for name, why in problems.items():
        print(f"preview: page {name} did not load: {why}", file=sys.stderr)
    failed = bool(problems)
    wanted = options.names or ["gallery", *known]
    jobs: list[tuple[str, str, object]] = []
    for name in wanted:
        if name == "gallery":
            jobs += [(name, scene, (lambda _ctx, build=build: build())) for scene, build in gallery.SCENES.items()]
        elif name in known:
            jobs += [(name, scene, setup) for scene, setup in page_scenes(known[name]).items()]
        else:
            print(f"preview: there is no page {name}", file=sys.stderr)
            return 2
    if options.out:
        options.out.mkdir(parents=True, exist_ok=True)
    for name, scene, setup in jobs:
        try:
            page = known.get(name)
            wide = options.wide and (page is None or page.wide)
            ctx = FakeContext(page, wide=wide)
            result = setup(ctx)
            widget = result if page is None else page.build(ctx)
            frame = widgets.vbox(widget, css="harbor h-surface")
            widgets.margins(widget, *[tokens.CARD_PADDING] * 4)
            width = tokens.CARD_WIDTH_WIDE if wide else tokens.CARD_WIDTH
            window = Gtk.Window(title=f"{name}: {scene}", decorated=False, child=widgets.Pinned(frame, width))
            window.present()
            if page is not None:
                ctx.show(**(result if isinstance(result, dict) else {}))
            if options.out is None:
                loop = GLib.MainLoop()
                window.connect("close-request", lambda *_: loop.quit())
                loop.run()
                continue
            window.set_focus(None)
            shot.quiet(ready=window.get_mapped)
            if page is not None and callable(result):
                result(widget)
                shot.quiet()
            if page is not None:
                shot.fit(window)
            path = options.out / f"{name}-{scene}{options.suffix}.png"
            size = shot.save(window, str(path), options.scale)
            print(f"{path.name} {size[0]}x{size[1]}")
            window.destroy()
        except Exception:  # noqa: BLE001 - one broken scene must not hide the others
            failed = True
            print(f"preview: {name}/{scene} failed", file=sys.stderr)
            traceback.print_exc()
    for problem in look.css_errors:
        failed = True
        print(f"preview: CSS {problem}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

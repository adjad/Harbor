"""Opens the real card for a person to try, with a pretend service behind it.

    python3 tests/linux/shell/try_card.py

Nothing is asked of a model, no account is used, and nothing is sent or moved: every answer is
invented (fake_service.py). Its settings are kept in a temporary folder and go when it ends.

--installed DIR         try an installed Harbor: the folder that holds its harbor_shell
--library DIR           Harbor's own gtk4-layer-shell, where the distribution has none
--shortcuts             also use Harbor's keyboard shortcuts. Your desktop may ask to save them, and a yes is
                        kept after this ends; you can take it back in your desktop's settings
--gnome-extension       first add Harbor's GNOME extension to your account; log out and in after it
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

WHAT_TO_ASK = """Harbor is open. Try these, then anything you like:
  What's on today?               an invented answer
  Move my boat notes             asks for your approval; nothing is moved
  Tell Priya I'm running late    a draft with a Send button; nothing is sent
Quit with Ctrl+Q in the card, from Harbor's menu in the bar, or with Ctrl+C here."""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--installed", type=Path, default=HERE.parents[2] / "linux")
    parser.add_argument("--library", default="")
    parser.add_argument("--shortcuts", action="store_true")
    parser.add_argument("--gnome-extension", action="store_true")
    options = parser.parse_args()
    if not (options.installed / "harbor_shell").is_dir():
        parser.error(f"there is no harbor_shell in {options.installed}")
    sys.path[:0] = [str(options.installed), str(HERE)]

    with tempfile.TemporaryDirectory(prefix="harbor-try-") as home:
        os.environ.update(XDG_CONFIG_HOME=home + "/config", XDG_STATE_HOME=home + "/state")

        from harbor_shell.surface import layer

        layer.preload(options.library or None)
        from fake_service import FakeService
        from gi.repository import Gio, GLib

        from harbor_shell.card import ctl
        from harbor_shell.card.app import App
        from harbor_shell.card.shell import extension_source
        from harbor_shell.kit import widgets
        from harbor_shell.pages import PageSpec, discover
        from harbor_shell.surface import hotkeys

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        running = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                                GLib.Variant("(s)", (ctl.APP_ID,)), None, Gio.DBusCallFlags.NONE, 5000, None).unpack()[0]
        if running:
            print("Harbor is already running. Quit it first: this would only open that one.", file=sys.stderr)
            return 1
        if options.gnome_extension:
            return add_extension(extension_source(), bus)

        if not options.shortcuts:
            hotkeys.Hotkeys.start = lambda _keys, _ask=False: None      # nothing of the person's is touched

        service = FakeService(patience=600, pause=0.05)
        found = discover()[0]
        if not any(page.id == "day" for page in found):     # a second page, to see what Harbor shows there
            found.append(PageSpec("day", "Day", 30, lambda _ctx: widgets.label("Nothing else today.")))
        app = App(lambda say, agreed: service, found=found)
        app.settings.set("setupFinished", True)
        print(WHAT_TO_ASK, flush=True)
        return app.run()


def add_extension(source: Path | None, bus) -> int:
    from gi.repository import GLib

    from harbor_shell.surface import gnome

    if source is None:
        print("This Harbor has no GNOME extension with it.", file=sys.stderr)
        return 1
    loop, said = GLib.MainLoop(), []
    gnome.install(source, lambda problem: (said.append(problem), loop.quit()), connection=bus)
    loop.run()
    print(said[0] or "The extension is added. Log out and back in, then run this again without --gnome-extension.")
    return 1 if said[0] else 0


if __name__ == "__main__":
    sys.exit(main())

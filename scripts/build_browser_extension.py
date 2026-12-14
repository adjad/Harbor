"""Put the Linux browser extension together, for Chromium-family browsers and for Firefox.

    python scripts/build_browser_extension.py FOLDER

writes FOLDER/chromium and FOLDER/firefox, ready to load unpacked. The same sources always
give the same bytes. Nothing is downloaded, and there is no switch for a looser build.

What the manifest asks for (browser-extension/linux/manifest.source.json), and why:

    activeTab    "Share this page": that one tab, only after the person opens the panel
    alarms       browsers stop an idle extension; only an alarm starts it again, to reconnect
    scripting    to put the reading code into a page the person allowed
    storage      storage.session: the one shared page, across such a stop; never on disk
    127.0.0.1    Chromium only, Harbor's four ports: browsers are closing off this computer's
                 addresses to anything without such a permission. Firefox cannot name a port
                 in one, so it is left out there.
    http, https  optional: none is given at install, the person allows each site
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "browser-extension" / "linux"
BROWSERS = ("chromium", "firefox")
# Named one by one, so that nothing else in those folders can end up in an extension.
OURS = ("address.js", "background.js", "page.js", "popup.css", "popup.html", "popup.js", "wire.js")
SHARED = ("live-acquisition.js", "model-view.js", "private-filter.js")
ICONS = ("16.png", "32.png", "48.png", "128.png")


def files(browser: str) -> dict[str, bytes]:
    """Every file of one extension, by its path inside it."""
    manifest = json.loads((SOURCE / "manifest.source.json").read_text(encoding="utf-8"))
    merged = {**manifest["common"], **manifest[browser]}
    found = {"manifest.json": (json.dumps(merged, indent=2, sort_keys=True) + "\n").encode("utf-8")}
    found |= {name: (SOURCE / name).read_bytes() for name in OURS}
    found |= {f"shared/{name}": (SOURCE.parent / "shared" / name).read_bytes() for name in SHARED}
    found |= {f"icons/{name}": (ROOT / "linux/packaging/icons" / name).read_bytes() for name in ICONS}
    return dict(sorted(found.items()))


def build(folder: Path) -> list[Path]:
    made = [folder / browser for browser in BROWSERS]
    for target in made:
        if target.exists():
            raise SystemExit(f"{target} is already there; choose an empty folder")
    for target in made:
        for name, raw in files(target.name).items():
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            path.chmod(0o644)
    return made


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python scripts/build_browser_extension.py FOLDER")
    for made in build(Path(sys.argv[1])):
        print(made)

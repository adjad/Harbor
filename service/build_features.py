"""What this build of Harbor includes, read once from the build itself.

whatsapp_enabled(): whether the WhatsApp connection is part of this build.
WhatsApp offers no official way for an app like Harbor to read or send, so a
packaged build leaves it out unless whoever built it asked for it
(build-support/pipeline.py --with-whatsapp, recorded as "whatsapp": true in
build_features.json beside this module, in Contents/Resources/build-info.json
and as HarborWhatsAppEnabled in Info.plist; the build checks that all three
agree).

- Packaged (the service runs from inside a built app: Contents/Info.plist
  beside it, found the way service/personal_style.py finds it, or the
  build-info.json a packaged Mac or Linux build writes beside backend/, where
  service/diagnostics.py reads it): on only when build_features.json beside
  this module says "whatsapp": true. That file is inside the backend's own
  folder on purpose: this is read while the service is being imported, and a
  packaged backend opens nothing else of the bundle then (the build's
  relocated smoke fails on any such read). Anything unreadable is off, and so
  is a layout that cannot be probed. The environment is ignored, so launching
  a packaged Harbor with a variable cannot turn WhatsApp on.
- A source checkout and the tests: on, unless HARBOR_WHATSAPP=0.

browser_link_enabled(): whether the link to the paired browser (service/browser/link,
Linux only) is part of this build. Off unless whoever built it asked for it, everywhere:

- Packaged: on only when build_features.json says "browser_link": true. The environment
  is ignored there too.
- A source checkout and the tests: on only with HARBOR_BROWSER_LINK=1.

Read once and kept; reset_for_tests() forgets the answer. Imports nothing from
the rest of Harbor (service/platforms/base.py imports this module).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ENV_WHATSAPP = "HARBOR_WHATSAPP"
ENV_BROWSER_LINK = "HARBOR_BROWSER_LINK"
FEATURES_FILE = "build_features.json"   # beside this module in a packaged build (pipeline.py writes it)
WHATSAPP_MODES = ("off", "read_only", "read_and_send")

_whatsapp: bool | None = None
_whatsapp_mode: str | None = None
_browser_link: bool | None = None


def _service_dir() -> Path:
    return Path(__file__).resolve().parent


def packaged(service_dir: Path | None = None) -> bool:
    """Whether `service_dir` (service/) sits inside a built Harbor: a Mac app's
    Contents/Resources/backend/service (Contents/Info.plist three levels up) or
    a build whose build-info.json is beside backend/ (Mac Resources/, Linux
    lib/harbor/)."""
    return _packaged(service_dir or _service_dir()) is not False


def _packaged(root: Path) -> bool | None:
    """True or False when the layout could be read; None when probing it failed.
    A folder too shallow to hold a bundle is plainly not one."""
    try:
        contents, resources = root.parents[2], root.parents[1]
    except IndexError:
        return False
    try:
        return (contents / "Info.plist").is_file() or (resources / "build-info.json").is_file()
    except OSError:
        return None


def decide_whatsapp_mode(service_dir: Path | None = None, environ=None) -> str:
    """Three-state WhatsApp build capability: "off" | "read_only" | "read_and_send".

    Separates 100% local read-only SQLite indexing (`ChatStorage.sqlite` via
    Full Disk Access, zero automation/scraping) from Accessibility-driven
    sending (`WhatsAppSender.swift`: `whatsapp://send` + synthetic Return).

    - Packaged builds read only build_features.json beside this module (never
      the environment): "whatsapp_mode": "read_only" enables read-only local
      indexing only; "whatsapp_mode": "read_and_send" or "whatsapp": true
      enables read+send (preview builds only); anything else is "off".
    - Source checkouts read HARBOR_WHATSAPP: "0"/"off" -> "off",
      "read_only"/"readonly" -> "read_only", otherwise "read_and_send"."""
    root = service_dir or _service_dir()
    found = _packaged(root)
    if found is None:
        return "off"
    if found:
        try:
            info = json.loads((root / FEATURES_FILE).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - missing or unreadable: not in this build
            return "off"
        if not isinstance(info, dict):
            return "off"
        raw_mode = info.get("whatsapp_mode")
        if raw_mode in WHATSAPP_MODES:
            return raw_mode
        return "read_and_send" if info.get("whatsapp") is True else "off"
    env = os.environ if environ is None else environ
    raw = str(env.get(ENV_WHATSAPP, "")).strip().lower()
    if raw in ("0", "off"):
        return "off"
    if raw in ("read_only", "readonly"):
        return "read_only"
    return "read_and_send"


def decide_whatsapp(service_dir: Path | None = None, environ=None) -> bool:
    """The answer whatsapp_enabled() keeps, worked out afresh (tests call this
    with a scratch tree). Only a clean "neither marker is there" reaches the
    environment: a layout that cannot be probed counts as a packaged build with
    an unreadable build_features.json, so off."""
    return decide_whatsapp_mode(service_dir, environ) != "off"


def _built_with(name: str, root: Path) -> bool | None:
    """What a packaged build's build_features.json says about `name`; None in a source checkout."""
    found = _packaged(root)
    if found is None:
        return False
    if not found:
        return None
    try:
        info = json.loads((root / FEATURES_FILE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - missing or unreadable: not in this build
        return False
    return isinstance(info, dict) and info.get(name) is True


def decide_browser_link(service_dir: Path | None = None, environ=None) -> bool:
    """The answer browser_link_enabled() keeps, worked out afresh. Off unless asked for."""
    built = _built_with("browser_link", service_dir or _service_dir())
    if built is not None:
        return built
    env = os.environ if environ is None else environ
    return str(env.get(ENV_BROWSER_LINK, "")).strip() == "1"


def browser_link_enabled() -> bool:
    global _browser_link
    if _browser_link is None:
        try:
            _browser_link = decide_browser_link()
        except Exception:  # noqa: BLE001 - fail closed
            _browser_link = False
    return _browser_link


def whatsapp_mode() -> str:
    global _whatsapp_mode
    if _whatsapp_mode is None:
        try:
            _whatsapp_mode = decide_whatsapp_mode()
        except Exception:  # noqa: BLE001 - fail closed
            _whatsapp_mode = "off"
    return _whatsapp_mode


def whatsapp_send_enabled() -> bool:
    """Whether Accessibility-driven WhatsApp sending is permitted in this build."""
    return whatsapp_mode() == "read_and_send"


def whatsapp_enabled() -> bool:
    global _whatsapp
    if _whatsapp is None:
        try:
            _whatsapp = decide_whatsapp()
        except Exception:  # noqa: BLE001 - fail closed
            _whatsapp = False
    return _whatsapp


def reset_for_tests() -> None:
    global _whatsapp, _whatsapp_mode, _browser_link
    _whatsapp = _whatsapp_mode = _browser_link = None

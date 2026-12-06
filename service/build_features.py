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

Read once and kept; reset_for_tests() forgets the answer. Imports nothing from
the rest of Harbor (service/platforms/base.py imports this module).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ENV_WHATSAPP = "HARBOR_WHATSAPP"
FEATURES_FILE = "build_features.json"   # beside this module in a packaged build (pipeline.py writes it)

_whatsapp: bool | None = None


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


def decide_whatsapp(service_dir: Path | None = None, environ=None) -> bool:
    """The answer whatsapp_enabled() keeps, worked out afresh (tests call this
    with a scratch tree). Only a clean "neither marker is there" reaches the
    environment: a layout that cannot be probed counts as a packaged build with
    an unreadable build_features.json, so off."""
    root = service_dir or _service_dir()
    found = _packaged(root)
    if found is None:
        return False
    if found:
        try:
            info = json.loads((root / FEATURES_FILE).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - missing or unreadable: not in this build
            return False
        return isinstance(info, dict) and info.get("whatsapp") is True
    env = os.environ if environ is None else environ
    return str(env.get(ENV_WHATSAPP, "")).strip() != "0"


def whatsapp_enabled() -> bool:
    global _whatsapp
    if _whatsapp is None:
        try:
            _whatsapp = decide_whatsapp()
        except Exception:  # noqa: BLE001 - fail closed
            _whatsapp = False
    return _whatsapp


def reset_for_tests() -> None:
    global _whatsapp
    _whatsapp = None

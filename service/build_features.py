"""What this build of Harbor includes, read once from the build itself.

whatsapp_enabled(): whether the WhatsApp connection is part of this build.
WhatsApp offers no official way for an app like Harbor to read or send, so a
packaged build leaves it out unless whoever built it asked for it
(build-support/pipeline.py --with-whatsapp, recorded as "whatsapp": true in
Contents/Resources/build-info.json and HarborWhatsAppEnabled in Info.plist).

- Packaged (the service runs from inside a built app: Contents/Info.plist
  beside it, found the way service/personal_style.py finds it, or the
  build-info.json a packaged Mac or Linux build writes beside backend/, where
  service/diagnostics.py reads it): on only when build-info.json says
  "whatsapp": true. Anything unreadable is off. The environment is ignored, so
  launching a packaged Harbor with a variable cannot turn WhatsApp on.
- A source checkout and the tests: on, unless HARBOR_WHATSAPP=0.

Read once and kept; reset_for_tests() forgets the answer. Imports nothing from
the rest of Harbor (service/platforms/base.py imports this module).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ENV_WHATSAPP = "HARBOR_WHATSAPP"

_whatsapp: bool | None = None


def _service_dir() -> Path:
    return Path(__file__).resolve().parent


def packaged(service_dir: Path | None = None) -> bool:
    """Whether `service_dir` (service/) sits inside a built Harbor: a Mac app's
    Contents/Resources/backend/service (Contents/Info.plist three levels up) or
    a build whose build-info.json is beside backend/ (Mac Resources/, Linux
    lib/harbor/)."""
    root = service_dir or _service_dir()
    try:
        return (root.parents[2] / "Info.plist").is_file() or (root.parents[1] / "build-info.json").is_file()
    except (IndexError, OSError):
        return False


def decide_whatsapp(service_dir: Path | None = None, environ=None) -> bool:
    """The answer whatsapp_enabled() keeps, worked out afresh (tests call this
    with a scratch tree)."""
    root = service_dir or _service_dir()
    if packaged(root):
        try:
            info = json.loads((root.parents[1] / "build-info.json").read_text(encoding="utf-8"))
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

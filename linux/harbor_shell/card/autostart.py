"""Starting at login: the desktop's own autostart folder, which every desktop but a bare
window manager reads."""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Mapping

NAME = "com.harbor.assistant.desktop"
READS_IT = ("GNOME", "KDE", "XFCE", "X-CINNAMON", "CINNAMON", "MATE", "LXQT", "LXDE", "BUDGIE", "COSMIC", "PANTHEON",
            "UNITY", "DEEPIN", "UBUNTU")


def file(environ: Mapping[str, str] = os.environ) -> Path:
    base = environ.get("XDG_CONFIG_HOME", "")
    folder = Path(base) if os.path.isabs(base) else Path(environ.get("HOME") or Path.home()) / ".config"
    return folder / "autostart" / NAME


def _executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def command(environ: Mapping[str, str] = os.environ) -> str:
    override = environ.get("HARBOR_BIN")
    if override:
        candidate = Path(override).expanduser()
        if _executable(candidate):
            return str(candidate)
    found = shutil.which("harbor", path=environ.get("PATH"))
    if found:
        return found
    home = Path(environ.get("HOME") or Path.home())
    local_bin = home / ".local" / "bin" / "harbor"
    if _executable(local_bin):
        return str(local_bin)
    try:
        from .. import paths
        installed = paths.layout(environ)
    except Exception:  # noqa: BLE001 - PathError or missing layout must not break autostart
        installed = None
    if installed is not None and installed.packaged:
        own = installed.root / "bin" / "harbor"
        if _executable(own):
            return str(own)
    return "harbor"


def _quoted(path: str) -> str:
    """An Exec argument, by the Desktop Entry rules."""
    for char in "\\`$\"":
        path = path.replace(char, "\\" + char)
    return '"' + path.replace("\\", "\\\\").replace("%", "%%") + '"'


def enabled(environ: Mapping[str, str] = os.environ) -> bool:
    try:
        lines = file(environ).read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    return not any(line.strip().lower() == "hidden=true" for line in lines)


def set_enabled(on: bool, environ: Mapping[str, str] = os.environ) -> str:
    """"" when it worked, else one sentence. Removing a package cannot reach a file in someone's home:
    TryExec has the desktop skip this one once Harbor is gone, and the mark lets the uninstaller know it."""
    target = file(environ)
    try:
        if not on:
            target.unlink(missing_ok=True)
            return ""
        target.parent.mkdir(parents=True, exist_ok=True)
        program = command(environ)
        target.write_text("[Desktop Entry]\nType=Application\nName=Harbor\nIcon=com.harbor.assistant\n"
                          "TryExec=" + program.replace("\\", "\\\\") + "\n"
                          f"Exec={_quoted(program)} window --hidden\n"
                          "X-GNOME-Autostart-enabled=true\nX-Harbor-Linux=true\n", encoding="utf-8")
    except OSError as error:
        return f"Harbor could not write {target}: {error.strerror}."
    names = environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    if not any(name in READS_IT for name in names):
        return f"Your desktop may not start this by itself. Add this to its startup: {program} window --hidden"
    return ""

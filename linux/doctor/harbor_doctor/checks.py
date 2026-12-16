"""Doctor's own probes, and the runner that asks each part of the service for its rows."""
from __future__ import annotations

import ctypes.util
from dataclasses import replace
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

from harbor_shell import fetch, paths
from harbor_shell.launcher import moe_refusal
from harbor_shell.lock import LockError

from . import LIMITED, MISSING, OK, Row

# Shared libraries llama-server loads from the system (read from its ELF NEEDED list).
ENGINE_LIBRARIES = ("libstdc++.so.6", "libgcc_s.so.1", "libgomp.so.1", "libssl.so.3", "libcrypto.so.3")
FEATURE_TIMEOUT_S = 60

# Runs on the service's Python. One area's fault must not hide the others' rows, and
# anything an area prints stays off the answer, which is the last line.
_ASK_FEATURES = """
import importlib, json, pkgutil, sys
sys.path[:0] = [part for part in sys.argv[1:] if part]
answer, sys.stdout = sys.stdout, sys.stderr
found = []
try:
    from service.linux import features
except ImportError:
    features = None
for module in pkgutil.iter_modules(features.__path__) if features else []:
    if module.name.startswith("_"):
        continue
    try:
        area = importlib.import_module("service.linux.features." + module.name)
        # doctor() answers from what is already known. In a process that has just started
        # nothing is, so an area may offer probe(): look now, and take a few seconds at most.
        getattr(area, "probe", lambda: None)()
        rows = [list(row) for row in getattr(area, "doctor", list)()]
        found.append({"area": getattr(area, "AREA", module.name), "rows": rows})
    except Exception as error:
        found.append({"area": module.name, "error": type(error).__name__})
print("\\n" + json.dumps(found), file=answer, flush=True)
"""


def _library(name: str) -> bool:
    try:
        ctypes.CDLL(name)
        return True
    except OSError:
        return False


def harbor(layout, environ) -> list[Row]:
    rows = []
    try:
        lock = layout.lock()
    except LockError as error:
        return [Row("Harbor", "Package", MISSING, f"The package is damaged; install it again. ({error})", needed=True)]
    if not layout.python.is_file() or (layout.site_packages is not None and not layout.site_packages.is_dir()):
        rows.append(Row("Harbor", "Package", MISSING, "Parts of the package are missing; install it again.", needed=True))
    else:
        rows.append(Row("Harbor", "Package", OK, "All its parts are here."))

    absent = tuple(name for name in ENGINE_LIBRARIES if not _library(name))
    if not layout.engine_server.is_file():
        rows.append(Row("Harbor", "Engine", MISSING, "The program that runs models is missing; install Harbor again.",
                        needed=True))
    elif absent:
        rows.append(Row("Harbor", "Engine", MISSING, f"It needs {', '.join(absent)} from your system.", absent, True))
    else:
        rows.append(Row("Harbor", "Engine", OK, "Ready to run a model on this computer."))

    asset = lock.model_asset()
    model = paths.model_path(lock, environ)
    if model.is_file() and model.stat().st_size == asset.size and not fetch.stamped(model, asset):
        # Not on stdout: that may be the answer a program reads.
        print(f"Checking the model file ({asset.size / 1e9:.1f} GB)…", file=sys.stderr, flush=True)
    if fetch.verified(model, asset, remember=False):
        rows.append(Row("Harbor", "Model", OK, f"{lock.model_id} is downloaded and checked."))
    elif model.exists():
        rows.append(Row("Harbor", "Model", LIMITED, "The downloaded file is not complete. Run: harbor setup"))
    else:
        rows.append(Row("Harbor", "Model", LIMITED,
                        f"Not downloaded yet ({asset.size / 1e9:.1f} GB). Run: harbor setup"))
    rows.append(data_folder(environ))
    return rows


def data_folder(environ) -> Row:
    """The data folder as it is. Only looks: Harbor itself makes it and closes it when it
    starts, except a ~/.moe that other accounts can write, which stops the start."""
    root = paths.data_root(environ)

    def row(state: str, text: str) -> Row:
        return Row("Harbor", "Private folder", state, text, needed=state == MISSING)

    # The launcher's own test, so the two never disagree; it reads ~/.moe even when
    # HARBOR_HOME names another data folder.
    refusal = moe_refusal(Path(environ.get("HOME") or Path.home()))
    if refusal is not None:
        return row(MISSING, f"Harbor will not start: {refusal}")
    try:
        info = root.stat()
    except FileNotFoundError:
        if root.is_symlink():
            return row(MISSING, f"{root} is a link to a folder that is not there.")
        above = next(folder for folder in root.parents if folder.exists())
        if above.is_dir() and os.access(above, os.W_OK | os.X_OK):
            return row(OK, f"Harbor will keep your data in {root}.")
        return row(MISSING, f"Harbor cannot make its folder {root}: you may not write to {above}.")
    except OSError as error:
        return row(MISSING, f"Harbor cannot read its folder {root} ({type(error).__name__}).")
    if not stat.S_ISDIR(info.st_mode):
        return row(MISSING, f"{root} is not a folder. Move it aside.")
    if info.st_uid != os.getuid():
        return row(MISSING, f"{root} belongs to another account.")
    if not os.access(root, os.R_OK | os.W_OK | os.X_OK):
        return row(MISSING, f"You may not write to {root}.")
    if info.st_mode & 0o077:
        return row(LIMITED, f"Other accounts on this computer may be able to open {root}. "
                            "Harbor closes it when it starts, if the disk keeps permissions.")
    return row(OK, f"Your data is in {root}, closed to other accounts.")


def without_home(text: str, environ) -> str:
    """`text` with the person's home folder written as ~: people paste this in bug reports."""
    homes = {home for home in (environ.get("HOME"), os.path.expanduser("~")) if home}
    homes |= {os.path.realpath(home) for home in homes}
    for parts in sorted({tuple(filter(None, home.split("/"))) for home in homes}, key=len, reverse=True):
        if parts:
            # However many slashes it is written with. /home/kim2, /home/kim-old and /home/kim.old are
            # other folders; a full stop that ends the sentence is not part of the name.
            text = re.sub("/+" + "/+".join(map(re.escape, parts)) + r"(?![\w-]|\.\w)", "~", text)
    return text


def window(environ) -> list[Row]:
    """GTK and libadwaita for this Python, and a screen to open on."""
    rows, wants = [], []
    try:
        import gi
    except ImportError:
        gi, wants = None, ["gi", "cairo", "Gtk-4.0", "Adw-1"]
    if gi is not None:
        try:
            import cairo  # noqa: F401
        except ImportError:
            wants.append("cairo")
        for name, version in (("Gtk", "4.0"), ("Adw", "1")):
            try:
                gi.require_version(name, version)
                importlib.import_module(f"gi.repository.{name}")
            except (ImportError, ValueError):
                wants.append(f"{name}-{version}")
        try:
            gi.require_foreign("cairo")
        except (ImportError, AttributeError):
            wants.append("gi-cairo")
    if wants and set(wants) <= {"cairo", "gi-cairo"}:
        rows.append(Row("Desktop", "Window", MISSING,
                        "Harbor's window needs PyGObject's cairo support to draw. Until then, harbor chat works in a terminal.",
                        tuple(wants)))
    elif wants:
        rows.append(Row("Desktop", "Window", MISSING,
                        "Harbor's window needs GTK 4 and libadwaita. Until then, harbor chat works in a terminal.",
                        tuple(wants)))
    elif not (environ.get("WAYLAND_DISPLAY") or environ.get("DISPLAY")):
        rows.append(Row("Desktop", "Window", LIMITED, "No screen in this session; harbor chat works here."))
    else:
        kind = "Wayland" if environ.get("WAYLAND_DISPLAY") else "X11"
        desktop = (environ.get("XDG_CURRENT_DESKTOP") or "").replace(":", " ").strip()
        rows.append(Row("Desktop", "Window", OK, f"Opens on this desktop ({f'{desktop}, ' if desktop else ''}{kind})."))
    return rows


def features(layout, environ) -> list[Row]:
    if not layout.python.is_file():
        return []
    argv = [str(layout.python), "-I", "-B", "-c", _ASK_FEATURES, str(layout.backend_root),
            str(layout.site_packages or "")]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=FEATURE_TIMEOUT_S,
                              cwd=layout.backend_root, env=dict(environ), stdin=subprocess.DEVNULL)
        answer = json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return [Row("Features", "Service", MISSING, "Harbor's service could not say what works here.")]
    rows = []
    for area in answer:
        group = str(area["area"]).replace("_", " ").capitalize()
        if "error" in area:
            rows.append(Row(group, "Check", LIMITED, f"This check stopped early ({area['error']})."))
        for row in area.get("rows", []):
            if len(row) < 3 or row[1] not in (OK, LIMITED, MISSING):
                continue
            wants = row[3] if len(row) > 3 and row[3] else ()
            wants = (wants,) if isinstance(wants, str) else tuple(str(want) for want in wants)
            rows.append(Row(group, str(row[0]), row[1], str(row[2]), wants if row[1] != OK else ()))
    return rows


def sandbox_rows() -> list[Row]:
    """Only until the sandbox's own area reports: is the program there at all."""
    if shutil.which("bwrap"):
        return []
    return [Row("Safety", "Sandbox", LIMITED,
                "Harbor will not run commands or skills without bubblewrap.", ("bwrap",))]


def everything(layout, environ=os.environ) -> list[Row]:
    found = harbor(layout, environ) + window(environ) + features(layout, environ)
    if not any(row.name.lower().startswith("sandbox") for row in found):
        found += sandbox_rows()
    # Here, for every area at once: a part's sentence may hold a path too.
    return [replace(row, name=without_home(row.name, environ), text=without_home(row.text, environ)) for row in found]


def python_note(environ=os.environ) -> str:
    return without_home(f"{sys.executable} ({sys.version.split()[0]})", environ)


def build_info(layout) -> dict:
    where = layout.backend_root.parent / "build-info.json" if layout.packaged else \
        Path(layout.root) / "build-support" / "toolchain.json"
    try:
        return json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}

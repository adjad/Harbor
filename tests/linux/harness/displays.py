"""Headless screens: sway for Wayland, Xvfb with a window manager for X11.

A headless compositor is not a real desktop: no GPU, no tray host, no second monitor.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

from . import Child, need, wait_for


def _shot_path(folder: Path, name: str) -> Path:
    # LINUX_SHOTS is the folder CI uploads; elsewhere the picture stays with the test.
    target = Path(os.environ.get("LINUX_SHOTS") or folder)
    target.mkdir(parents=True, exist_ok=True)
    return target / (re.sub(r"[^A-Za-z0-9._-]+", "-", name) + ".png")


class X11Display:
    kind = "x11"

    def __init__(self, folder: Path, size: str = "1440x900"):
        need("Xvfb", "openbox", "import")
        self.folder = folder
        numbers = folder / "display-number"
        with open(numbers, "wb") as out:
            self._server = subprocess.Popen(
                ["Xvfb", "-displayfd", str(out.fileno()), "-screen", "0", f"{size}x24",
                 "-nolisten", "tcp", "+extension", "RANDR"],
                pass_fds=(out.fileno(),), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        number = wait_for(lambda: numbers.read_text().strip(), "Xvfb", self._server)
        self.env = {"DISPLAY": f":{number}", "GDK_BACKEND": "x11", "XDG_SESSION_TYPE": "x11",
                    "WAYLAND_DISPLAY": "", "GSK_RENDERER": "cairo"}
        log = folder / "openbox.log"
        self._wm = Child(["openbox"], log=log, env={**os.environ, **self.env})
        self._children = [self._wm]

    def screenshot(self, name: str) -> Path:
        path = _shot_path(self.folder, name)
        subprocess.run(["import", "-window", "root", str(path)], check=True, timeout=30,
                       env={**os.environ, **self.env})
        return path

    def stop(self) -> None:
        self._wm.stop()
        self._server.terminate()
        self._server.wait(10)


class SwayDisplay:
    kind = "wayland"

    def __init__(self, folder: Path, size: str = "1440x900", config: str = ""):
        need("sway", "swaymsg", "grim")
        self.folder = folder
        self.runtime = folder / "run"
        self.runtime.mkdir(mode=0o700)
        settings = folder / "sway.conf"
        settings.write_text(f"output HEADLESS-1 resolution {size} position 0 0\n"
                            f"default_border none\n{config}\n")
        env = {key: value for key, value in os.environ.items()
               if key not in ("DISPLAY", "WAYLAND_DISPLAY", "SWAYSOCK")}
        env.update(XDG_RUNTIME_DIR=str(self.runtime), WLR_BACKENDS="headless",
                   WLR_LIBINPUT_NO_DEVICES="1", WLR_RENDERER="pixman",
                   SWAYSOCK=str(self.runtime / "sway.sock"))
        log = folder / "sway.log"
        self._sway = Child(["sway", "-c", settings], log=log, env=env)

        def socket_name():
            return next((item.name for item in sorted(self.runtime.glob("wayland-*"))
                         if not item.name.endswith(".lock")), None)
        display = wait_for(socket_name, "sway", self._sway.process, log)
        self.env = {"XDG_RUNTIME_DIR": str(self.runtime), "WAYLAND_DISPLAY": display,
                    "SWAYSOCK": env["SWAYSOCK"], "GDK_BACKEND": "wayland",
                    "XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "sway",
                    "GSK_RENDERER": "cairo", "DISPLAY": ""}
        wait_for(lambda: self.msg("-t", "get_version", check=False), "sway's socket",
                 self._sway.process, log)

    def msg(self, *args: str, check: bool = True) -> str:
        out = subprocess.run(["swaymsg", "-r", *args], capture_output=True, text=True, timeout=20,
                             env={**os.environ, **self.env}, check=check)
        return out.stdout if out.returncode == 0 else ""

    def screenshot(self, name: str) -> Path:
        path = _shot_path(self.folder, name)
        subprocess.run(["grim", str(path)], check=True, timeout=30,
                       env={**os.environ, **self.env})
        return path

    def stop(self) -> None:
        self._sway.stop()

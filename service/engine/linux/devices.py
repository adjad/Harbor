"""What the engine can run on, read from the engine itself.

`llama-server --list-devices` prints one line per device that is not the plain CPU
(common/arg.cpp in the pinned build):

      Vulkan0: AMD Radeon 780M (RADV PHOENIX) (16020 MiB, 15210 MiB free)

and the Vulkan backend logs each device's driver and whether it shares system memory
("uma: 1"). No other program is needed. With no Vulkan loader on the system the engine
silently leaves Vulkan out, so "no graphics device" is a normal answer here.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

NO_CARD = "No graphics card Harbor can use was found."
LIST_TIMEOUT = 60       # a first driver start can compile its own shaders
# Drivers that draw on the CPU. They list as a graphics device and are far slower than
# the engine's own CPU code.
_SOFTWARE = re.compile(r"llvmpipe|lavapipe|softpipe|swiftshader|software rasterizer", re.I)
_LINE = re.compile(r"^\s+([A-Za-z]+)(\d+): (.+) \((\d+) MiB, (\d+) MiB free\)\s*$")
_UMA = re.compile(r"ggml_vulkan: (\d+) = (.+) \(([^()]*(?:\([^()]*\))?[^()]*)\) \| uma: (\d)")
_BACKENDS = {"vulkan": "vulkan", "cuda": "cuda"}
# Intel's separate cards have a model number (Arc A770, B580); its built-in ones are
# "Arc Graphics", "Arc 140V", "Iris Xe", "UHD".
_INTEL_CARD = re.compile(r"\bArc(?:\(TM\))?\s+(?:Pro\s+)?[AB]\d{2,3}", re.I)

DISCRETE, INTEGRATED, CPU_KIND = "discrete", "integrated", "cpu"


@dataclass(frozen=True)
class Device:
    id: str             # what --device takes: "Vulkan0", "CUDA0", "none" for the CPU
    backend: str        # "vulkan", "cuda" or "cpu"
    name: str
    kind: str           # "discrete", "integrated" or "cpu"
    total_mb: int = 0
    free_mb: int = 0
    driver: str = ""

    @property
    def key(self) -> str:
        """Stable across restarts: the engine's numbers follow the driver's order, names don't."""
        return f"{self.backend}:{self.name}"

    @property
    def label(self) -> str:
        return "Processor" if self.kind == CPU_KIND else self.name


CPU = Device("none", "cpu", "CPU", CPU_KIND)


def _kind(backend: str, name: str, uma: bool | None) -> str:
    if uma is not None:
        return INTEGRATED if uma else DISCRETE
    if backend == "cuda" or "nvidia" in name.lower() or "geforce" in name.lower():
        return DISCRETE
    if "intel" in name.lower():
        return DISCRETE if _INTEL_CARD.search(name) else INTEGRATED
    if re.search(r"\bRadeon (?:RX|Pro|VII)\b", name, re.I):
        return DISCRETE
    return INTEGRATED       # the cautious guess: it is then measured before it is trusted


def parse(output: str) -> list[Device]:
    logged = {}
    for index, name, driver, uma in _UMA.findall(output):
        logged[index] = (name, driver, uma == "1")
    found, listing = [], False
    for line in output.splitlines():
        if line.startswith("Available devices:"):
            listing = True
            continue
        match = _LINE.match(line) if listing else None
        if not match:
            continue
        prefix, index, name, total, free = match.groups()
        backend = _BACKENDS.get(prefix.lower())
        if backend is None:
            continue
        driver, uma = "", None
        if backend == "vulkan" and index in logged and logged[index][0] == name:
            _, driver, uma = logged[index]
        if _SOFTWARE.search(name) or _SOFTWARE.search(driver):
            continue
        found.append(Device(prefix + index, backend, name, _kind(backend, name, uma), int(total), int(free), driver))
    return found


def list_devices(server: Path, *, run=subprocess.run, environ: dict | None = None) -> tuple[list[Device], str]:
    """(devices, why there are none): NO_CARD, or that the listing itself failed. A driver that crashes the listing is one more
    reason to use the CPU, never an error for the person."""
    from .process import engine_environment
    try:
        done = run([str(server), "-lv", "5", "--list-devices"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                   stderr=subprocess.STDOUT, env=environ or engine_environment(), timeout=LIST_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return [], "The graphics driver didn't answer."
    except OSError as error:
        return [], f"The engine couldn't start ({error.strerror or error})."
    output = done.stdout.decode("utf-8", "replace")
    if done.returncode != 0 and "Available devices:" not in output:
        return [], "The graphics driver stopped the engine while it looked for a graphics card."
    found = parse(output)
    return found, "" if found else NO_CARD


# -- when to measure again ---------------------------------------------------------------------

_ICD_FOLDERS = ("/usr/share/vulkan/icd.d", "/usr/local/share/vulkan/icd.d", "/etc/vulkan/icd.d")
_LIBRARY_FOLDERS = ("/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu", "/usr/lib64", "/usr/lib",
                    "/lib/x86_64-linux-gnu", "/lib64", "/lib")


def _library(name: str, root: Path) -> Path | None:
    if os.path.isabs(name):
        path = root / name.lstrip("/")
        return path if path.exists() else None
    for folder in _LIBRARY_FOLDERS:
        path = root / folder.lstrip("/") / name
        if path.exists():
            return path
    return None


def nvidia_driver(root: Path = Path("/")) -> str:
    """The NVIDIA kernel driver's version, or ""."""
    try:
        text = (root / "sys/module/nvidia/version").read_text().strip()
    except OSError:
        return ""
    return text if re.fullmatch(r"\d+(?:\.\d+){1,3}", text) else ""


def driver_stamp(root: Path = Path("/")) -> list[str]:
    """Names, sizes and times of the Vulkan drivers installed, and NVIDIA's version: it
    changes when a driver is added, removed or updated, whatever the distribution."""
    stamp = []
    for folder in _ICD_FOLDERS:
        for manifest in sorted((root / folder.lstrip("/")).glob("*.json")):
            try:
                name = json.loads(manifest.read_text())["ICD"]["library_path"]
                library = _library(name, root)
                info = library.stat() if library else None
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            stamp.append(f"{manifest.name}:{info.st_size}:{int(info.st_mtime)}" if info else f"{manifest.name}:missing")
    if version := nvidia_driver(root):
        stamp.append(f"nvidia:{version}")
    return stamp

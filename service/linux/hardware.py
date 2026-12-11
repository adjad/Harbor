"""What this Linux computer is made of, read from /proc and /sys.

Never runs a program, never imports a desktop library, never raises: a number that cannot be
read is None, never 0, so "no memory" is not mistaken for a very small computer. NVIDIA cards
show their identity only (their memory needs the vendor's library, which is not read here).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# Where the kernel publishes its tables. Tests point these at a made-up tree.
PROC = Path("/proc")
SYS = Path("/sys")

_VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
_CARD = re.compile(r"card\d+")
_GIB = 1 << 30
# An AMD chip that carves its video memory out of system memory keeps that carve-out small
# next to the shared pool; a discrete card does not. Not measured on real chips.
_AMD_CARVE_OUT_MAX = 4 * _GIB


@dataclass(frozen=True)
class Gpu:
    vendor: str                     # nvidia, amd, intel, or the vendor id as read
    name: str | None
    vram_total: int | None          # bytes
    vram_free: int | None
    integrated: bool


@dataclass(frozen=True)
class Hardware:
    cpu_name: str | None
    physical_cores: int | None
    ram_total: int | None           # bytes
    ram_available: int | None
    gpus: tuple[Gpu, ...] = ()


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return ""


def _number(path: Path) -> int | None:
    try:
        return int(_text(path), 0)
    except ValueError:
        return None


def meminfo(proc: Path | None = None) -> dict[str, int]:
    """/proc/meminfo as {name: bytes}; empty when it cannot be read."""
    out: dict[str, int] = {}
    for line in _text((PROC if proc is None else proc) / "meminfo").splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if not parts or not parts[0].isdigit():
            continue
        out[name.strip()] = int(parts[0]) * (1024 if parts[1:] == ["kB"] else 1)
    return out


def _cpu() -> tuple[str | None, int | None]:
    blocks = [b for b in _text(PROC / "cpuinfo").split("\n\n") if b.strip()]
    fields = [dict(_split(line) for line in b.splitlines() if ":" in line) for b in blocks]
    name = next((f[k] for f in fields for k in ("model name", "Model") if f.get(k)), None)
    if name is None:        # ARM boards without a model line in cpuinfo
        name = _text(PROC / "device-tree" / "model").strip("\x00 ") or None
    cores = {(f["physical id"], f["core id"]) for f in fields if "physical id" in f and "core id" in f}
    if cores:
        return name, len(cores)
    threads = sum(1 for f in fields if "processor" in f)
    return name, threads or None


def _split(line: str) -> tuple[str, str]:
    key, _, value = line.partition(":")
    return key.strip(), value.strip()


def _gpu(card: Path) -> Gpu | None:
    device = card / "device"
    vendor_id = _text(device / "vendor").lower()
    if not vendor_id:
        return None                                 # a virtual card, not a PCI device
    vendor = _VENDORS.get(vendor_id, vendor_id)
    name = _text(device / "product_name") or None
    total = free = None
    integrated = False
    if vendor == "amd":
        total = _number(device / "mem_info_vram_total")
        used = _number(device / "mem_info_vram_used")
        if total is not None and used is not None:
            free = max(total - used, 0)
        integrated = total is not None and total <= _AMD_CARVE_OUT_MAX \
            and (_number(device / "mem_info_gtt_total") or 0) > total
    elif vendor == "intel":
        # Intel's own graphics sit at PCI address 00:02.0; an Arc card sits behind a bridge.
        try:
            integrated = device.resolve().name.endswith(":00:02.0")
        except OSError:
            integrated = False
    return Gpu(vendor, name, total, free, integrated)


def _gpus() -> tuple[Gpu, ...]:
    try:
        cards = sorted(p for p in (SYS / "class" / "drm").iterdir() if _CARD.fullmatch(p.name))
    except OSError:
        return ()
    return tuple(g for g in map(_gpu, cards) if g is not None)


def detect() -> Hardware:
    """The CPU, memory and graphics cards, as far as the kernel says."""
    try:
        memory = meminfo()
        cpu_name, cores = _cpu()
        return Hardware(cpu_name, cores, memory.get("MemTotal"), memory.get("MemAvailable"), _gpus())
    except Exception:  # noqa: BLE001 - documented never to raise
        log.exception("could not read the hardware")
        return Hardware(None, None, None, None, ())

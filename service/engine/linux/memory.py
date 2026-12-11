"""Memory on Linux: how much, how much is free, and how hard the kernel is fighting for it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

NORMAL, WARN, CRITICAL, UNKNOWN = "normal", "warn", "critical", "unknown"


@dataclass(frozen=True)
class Memory:
    total_mb: int       # 0 when it could not be read
    available_mb: int


def _number(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None     # "max": no limit


def _cgroup(proc: Path, sysfs: Path) -> tuple[int, int] | None:
    """(limit, used) in bytes of the tightest cgroup v2 limit on this process, if any."""
    try:
        lines = (proc / "self" / "cgroup").read_text().splitlines()
    except OSError:
        return None
    relative = next((line[3:] for line in lines if line.startswith("0::")), None)
    if relative is None:
        return None
    root = sysfs / "fs" / "cgroup"
    tightest, folder = None, root / relative.lstrip("/")
    for _ in range(32):
        limit = _number(folder / "memory.max")
        if limit is not None and (tightest is None or limit < tightest[0]):
            tightest = (limit, _number(folder / "memory.current") or 0)
        if folder == root or root not in folder.parents:
            break
        folder = folder.parent
    return tightest


def read(proc: Path = Path("/proc"), sysfs: Path = Path("/sys")) -> Memory:
    """Never raises. The same test override as a Mac applies (HARBOR_SIMULATE_MEMORY_GB)."""
    from service.setup.hardware import simulated_memory_bytes
    values = {}
    try:
        for name, value in re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)\s+kB", (proc / "meminfo").read_text(), re.M):
            values[name] = int(value) * 1024
    except OSError:
        pass
    total = values.get("MemTotal", 0)
    available = values.get("MemAvailable", 0)
    group = _cgroup(proc, sysfs) if total else None
    if group is not None and group[0] < total:
        total = group[0]
        available = min(available, max(0, group[0] - group[1]))
    simulated = simulated_memory_bytes(total)
    if simulated < total:
        available = max(0, available - (total - simulated))
        total = simulated
    return Memory(total // 2**20, available // 2**20)


def pressure(proc: Path = Path("/proc")) -> str:
    """The kernel's own measure of time lost waiting for memory (PSI), else free memory."""
    try:
        text = (proc / "pressure" / "memory").read_text()
        some = re.search(r"^some avg10=([\d.]+)", text, re.M)
        full = re.search(r"^full avg10=([\d.]+)", text, re.M)
        if some and full:
            if float(full.group(1)) >= 10 or float(some.group(1)) >= 40:
                return CRITICAL
            return WARN if float(some.group(1)) >= 10 else NORMAL
    except (OSError, ValueError):
        pass
    now = read(proc)
    if now.total_mb <= 0:
        return UNKNOWN
    left = now.available_mb / now.total_mb
    return CRITICAL if left < 0.04 else WARN if left < 0.10 else NORMAL

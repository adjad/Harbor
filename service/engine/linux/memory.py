"""Memory on Linux: how much, how much is free, and how hard the kernel is fighting for it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

NORMAL, WARN, CRITICAL, UNKNOWN = "normal", "warn", "critical", "unknown"
# How much swap counts as room for a model. Free swap isn't free memory: the model is read
# in full for every word, so none of it may be there. Swap only lets the kernel move out what
# other programs aren't using. Half, because on many systems swap is compressed memory (zram)
# and what is moved out still takes part of its size; and at most this much, because a slow
# disk takes about ten seconds to write it while everything waits.
SWAP_COUNTED_MB = 1024


@dataclass(frozen=True)
class Memory:
    total_mb: int       # 0 when it could not be read
    available_mb: int
    swap_free_mb: int = 0

    @property
    def usable_mb(self) -> int:
        """What a model may take right now."""
        return self.available_mb + min(self.swap_free_mb // 2, SWAP_COUNTED_MB)


def _number(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    return int(text) if text.isdigit() else None     # "max": no limit


def _file_cache(folder: Path) -> int:
    """Files a cgroup read and no longer uses: counted as used, and given up when asked."""
    try:
        found = re.search(r"^inactive_file (\d+)$", (folder / "memory.stat").read_text(), re.M)
    except OSError:
        return 0
    return int(found.group(1)) if found else 0


def _cgroup(proc: Path, sysfs: Path) -> tuple[int, int, int | None] | None:
    """(limit, left, swap left) in bytes under the cgroup v2 limits on this process, if any.
    Each is the tightest of all the groups it is in; no limit on swap is None."""
    try:
        lines = (proc / "self" / "cgroup").read_text().splitlines()
    except OSError:
        return None
    relative = next((line[3:] for line in lines if line.startswith("0::")), None)
    if relative is None:
        return None
    root = sysfs / "fs" / "cgroup"
    limits, left, swap, folder = [], [], [], root / relative.lstrip("/")
    for _ in range(32):
        limit = _number(folder / "memory.max")
        if limit is not None:
            used = max(0, (_number(folder / "memory.current") or 0) - _file_cache(folder))
            limits.append(limit)
            left.append(max(0, limit - used))
        if (most := _number(folder / "memory.swap.max")) is not None:
            swap.append(max(0, most - (_number(folder / "memory.swap.current") or 0)))
        if folder == root or root not in folder.parents:
            break
        folder = folder.parent
    return (min(limits), min(left), min(swap, default=None)) if limits else None


def read(proc: Path = Path("/proc"), sysfs: Path = Path("/sys")) -> Memory:
    """Never raises. The same test override as a Mac applies (HARBOR_SIMULATE_MEMORY_GB)."""
    from service.setup.hardware import simulated_memory_bytes
    values = {}
    try:
        for name, value in re.findall(r"^(MemTotal|MemAvailable|SwapFree):\s+(\d+)\s+kB", (proc / "meminfo").read_text(), re.M):
            values[name] = int(value) * 1024
    except OSError:
        pass
    total = values.get("MemTotal", 0)
    available, swap = values.get("MemAvailable", 0), values.get("SwapFree", 0)
    group = _cgroup(proc, sysfs) if total else None
    if group is not None:
        total, available = min(total, group[0]), min(available, group[1])
        swap = swap if group[2] is None else min(swap, group[2])
    simulated = simulated_memory_bytes(total)
    if simulated < total:
        available = max(0, available - (total - simulated))
        total = simulated
    return Memory(total // 2**20, available // 2**20, swap // 2**20)


def own_mb(pid: int, proc: Path = Path("/proc")) -> int:
    """What a process alone holds and gives back when it ends, without the files it maps.
    0 when it can't be read."""
    try:
        found = re.search(r"^RssAnon:\s+(\d+) kB", (proc / str(pid) / "status").read_text(), re.M)
    except OSError:
        return 0
    return int(found.group(1)) // 1024 if found else 0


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

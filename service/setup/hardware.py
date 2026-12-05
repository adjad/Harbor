"""What Mac Harbor is running on, so setup can recommend a model that fits."""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from service import hostplatform

Runner = Callable[[list[str]], str]


def _sysctl(args: list[str]) -> str:
    return subprocess.run(["/usr/sbin/sysctl", "-n", *args], capture_output=True,
                          text=True, timeout=3, check=False).stdout.strip()


@dataclass(frozen=True)
class Hardware:
    chip: str
    ram_gb: int

    @property
    def tier(self) -> str:
        """`roomy` 32+ GB, `comfortable` 24-31, `standard` 16-23, `tight` below 16."""
        if self.ram_gb >= 32:
            return "roomy"
        if self.ram_gb >= 24:
            return "comfortable"
        if self.ram_gb >= 16:
            return "standard"
        return "tight"


def _linux_hardware(proc: Path = Path("/proc")) -> Hardware:
    """Linux has no sysctl keys for these: RAM from /proc/meminfo, the CPU's name
    from /proc/cpuinfo. Never raises."""
    ram_gb, chip = 0, ""
    try:
        found = re.search(r"^MemTotal:\s+(\d+)\s+kB", (proc / "meminfo").read_text(), re.M)
        ram_gb = round(int(found.group(1)) * 1024 / 2**30) if found else 0
    except (OSError, ValueError):
        pass
    try:
        found = re.search(r"^model name\s*:\s*(.+)$", (proc / "cpuinfo").read_text(), re.M)
        chip = found.group(1).strip() if found else ""
    except (OSError, ValueError):
        pass
    return Hardware(chip=chip or "Unknown CPU", ram_gb=max(ram_gb, 0))


# Testing only: HARBOR_SIMULATE_MEMORY_GB=8 makes Harbor size itself as if the Mac had
# that much memory (setup's model choice, the engine's memory ceiling, the memory
# saver), so the 8 GB tier can be tried on a bigger Mac. It never raises a reading:
# a value above the real memory is ignored.
SIMULATE_MEMORY_ENV = "HARBOR_SIMULATE_MEMORY_GB"


def simulated_memory_bytes(real_bytes: int) -> int:
    """`real_bytes`, or less when HARBOR_SIMULATE_MEMORY_GB asks for a smaller Mac. Pure
    apart from the environment read."""
    raw = os.environ.get(SIMULATE_MEMORY_ENV, "").strip()
    try:
        wanted = int(raw) * 2**30 if raw else 0
    except ValueError:
        return real_bytes
    if wanted <= 0 or (real_bytes > 0 and wanted >= real_bytes):
        return real_bytes
    return wanted


def detect_hardware(run: Runner = _sysctl) -> Hardware:
    """Never raises: an unreadable value degrades to the most cautious tier."""
    if hostplatform.IS_LINUX and run is _sysctl:
        return _linux_hardware()
    try:
        ram_gb = round(simulated_memory_bytes(int(run(["hw.memsize"]))) / 2**30)
    except (ValueError, OSError, subprocess.SubprocessError):
        ram_gb = 0
    try:
        chip = run(["machdep.cpu.brand_string"]) or "Apple silicon"
    except (OSError, subprocess.SubprocessError):
        chip = "Apple silicon"
    return Hardware(chip=chip, ram_gb=max(ram_gb, 0))


_cached: Hardware | None = None


def current_hardware() -> Hardware:
    """Detected once per process: memory and chip do not change while Harbor runs.
    A failed read (ram 0) is not cached, so a transient error can recover."""
    global _cached
    if _cached is None:
        found = detect_hardware()
        if found.ram_gb <= 0:
            return found
        _cached = found
    return _cached


def detect_translated(run: Runner = _sysctl) -> bool:
    """True when this process runs under Rosetta: the Intel build on an Apple silicon Mac.
    A Mac or macOS without the key (an Intel Mac) is native, and so is any read that fails."""
    try:
        return run(["sysctl.proc_translated"]).strip() == "1"
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


_translated: bool | None = None


def translated() -> bool:
    """Read once per process: a process never changes how it is run."""
    global _translated
    if _translated is None:
        _translated = detect_translated()
    return _translated

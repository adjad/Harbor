"""service/linux/hardware.py: what /proc and /sys say about this computer.

Made-up trees only: no real hardware, no program run, no driver library.
"""
from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

from service.linux import hardware

GIB = 1 << 30

CPUINFO_SMT = """\
processor\t: 0
model name\t: Invented Core X1 @ 3.00GHz
physical id\t: 0
core id\t\t: 0

processor\t: 1
model name\t: Invented Core X1 @ 3.00GHz
physical id\t: 0
core id\t\t: 1

processor\t: 2
model name\t: Invented Core X1 @ 3.00GHz
physical id\t: 0
core id\t\t: 0

processor\t: 3
model name\t: Invented Core X1 @ 3.00GHz
physical id\t: 0
core id\t\t: 1
"""


@pytest.fixture
def tree(tmp_path, monkeypatch):
    (tmp_path / "proc").mkdir()
    (tmp_path / "sys" / "class" / "drm").mkdir(parents=True)
    monkeypatch.setattr(hardware, "PROC", tmp_path / "proc")
    monkeypatch.setattr(hardware, "SYS", tmp_path / "sys")
    return tmp_path


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def card(tree: Path, name: str, **files: str) -> Path:
    device = tree / "sys" / "class" / "drm" / name / "device"
    for file, text in files.items():
        write(device / file, text)
    return device


def test_memory_and_cpu_are_read(tree):
    write(tree / "proc" / "meminfo", "MemTotal:       16384000 kB\nMemFree: 1 kB\nMemAvailable:    8192000 kB\n")
    write(tree / "proc" / "cpuinfo", CPUINFO_SMT)
    found = hardware.detect()
    assert found.ram_total == 16384000 * 1024
    assert found.ram_available == 8192000 * 1024
    assert found.cpu_name == "Invented Core X1 @ 3.00GHz"
    assert found.physical_cores == 2                    # four hardware threads, two cores
    assert found.gpus == ()


def test_two_sockets_count_each_core_once(tree):
    blocks = [f"processor : {i}\nmodel name : Invented\nphysical id : {i // 2}\ncore id : {i % 2}\n"
              for i in range(4)]
    write(tree / "proc" / "cpuinfo", "\n".join(blocks))
    assert hardware.detect().physical_cores == 4


def test_a_board_without_core_ids_counts_processors_and_names_itself_from_cpuinfo(tree):
    write(tree / "proc" / "cpuinfo", "processor : 0\n\nprocessor : 1\n\nprocessor : 2\n\nprocessor : 3\n\n"
          "Model\t\t: Invented Board 7\n")
    found = hardware.detect()
    assert found.physical_cores == 4
    assert found.cpu_name == "Invented Board 7"


def test_the_device_tree_names_a_cpu_cpuinfo_does_not(tree):
    write(tree / "proc" / "cpuinfo", "processor : 0\n")
    write(tree / "proc" / "device-tree" / "model", "Invented Single Board\x00")
    assert hardware.detect().cpu_name == "Invented Single Board"


def test_nothing_readable_is_none_never_zero(tree):
    found = hardware.detect()
    assert (found.cpu_name, found.physical_cores, found.ram_total, found.ram_available) == (None,) * 4
    assert found.gpus == ()


def test_meminfo_edge_lines_are_skipped_not_fatal(tree):
    write(tree / "proc" / "meminfo", "garbage\nMemTotal: lots kB\nMemAvailable: 2048\nHugePages_Total:  0\n")
    found = hardware.detect()
    assert found.ram_total is None                       # not a number
    assert found.ram_available == 2048                   # no unit: bytes as written
    assert hardware.meminfo()["HugePages_Total"] == 0


def test_a_missing_proc_never_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(hardware, "PROC", tmp_path / "absent")
    monkeypatch.setattr(hardware, "SYS", tmp_path / "also-absent")
    assert hardware.detect().ram_total is None


def test_a_proc_that_is_a_file_never_raises(monkeypatch, tmp_path):
    odd = write(tmp_path / "proc", "not a directory")
    monkeypatch.setattr(hardware, "PROC", odd)
    monkeypatch.setattr(hardware, "SYS", odd)
    assert hardware.detect().cpu_name is None


# -- graphics -----------------------------------------------------------------------

def test_a_discrete_amd_card_has_free_video_memory(tree):
    card(tree, "card0", vendor="0x1002\n", product_name="Invented RX 9000\n",
         mem_info_vram_total=str(16 * GIB), mem_info_vram_used=str(4 * GIB),
         mem_info_gtt_total=str(32 * GIB))
    (gpu,) = hardware.detect().gpus
    assert (gpu.vendor, gpu.name, gpu.integrated) == ("amd", "Invented RX 9000", False)
    assert (gpu.vram_total, gpu.vram_free) == (16 * GIB, 12 * GIB)


def test_an_amd_chip_with_a_small_carve_out_is_integrated(tree):
    card(tree, "card0", vendor="0x1002", mem_info_vram_total=str(GIB // 2),
         mem_info_vram_used=str(GIB // 4), mem_info_gtt_total=str(16 * GIB))
    (gpu,) = hardware.detect().gpus
    assert gpu.integrated is True and gpu.name is None and gpu.vram_free == GIB // 4


def test_used_above_total_never_gives_negative_free(tree):
    card(tree, "card0", vendor="0x1002", mem_info_vram_total="100", mem_info_vram_used="150")
    assert hardware.detect().gpus[0].vram_free == 0


def test_unreadable_amd_numbers_are_none(tree):
    card(tree, "card0", vendor="0x1002", mem_info_vram_total="many\n")
    (gpu,) = hardware.detect().gpus
    assert (gpu.vram_total, gpu.vram_free, gpu.integrated) == (None, None, False)


def test_nvidia_shows_identity_only(tree):
    card(tree, "card0", vendor="0x10DE")
    (gpu,) = hardware.detect().gpus
    assert gpu == hardware.Gpu("nvidia", None, None, None, False)


def test_intel_graphics_at_the_integrated_address_are_integrated_and_a_card_behind_a_bridge_is_not(tree):
    for index, address in enumerate(("0000:00:02.0", "0000:03:00.0")):
        real = tree / "sys" / "devices" / address
        write(real / "vendor", "0x8086\n")
        cardpath = tree / "sys" / "class" / "drm" / f"card{index}"
        cardpath.mkdir(parents=True)
        (cardpath / "device").symlink_to(real)
    first, second = hardware.detect().gpus
    assert (first.vendor, first.integrated) == ("intel", True)
    assert (second.vendor, second.integrated) == ("intel", False)
    assert first.vram_total is None and second.vram_free is None


def test_an_unknown_vendor_keeps_its_id_and_ports_and_virtual_cards_are_skipped(tree):
    card(tree, "card0", vendor="0x1234")
    card(tree, "card0-DP-1", vendor="0x1002")                    # a connector, not a card
    card(tree, "renderD128", vendor="0x1002")
    card(tree, "card1", boot_vga="1")                            # no vendor file: not a PCI card
    assert [g.vendor for g in hardware.detect().gpus] == ["0x1234"]


def test_cards_come_in_a_steady_order(tree):
    for name, vendor in (("card1", "0x10de"), ("card0", "0x1002")):
        card(tree, name, vendor=vendor)
    assert [g.vendor for g in hardware.detect().gpus] == ["amd", "nvidia"]


# -- what it must never do ----------------------------------------------------------

def test_it_runs_no_program(tree, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("hardware.detect ran a program")
    for owner, name in ((subprocess, "run"), (subprocess, "Popen"), (os, "system"), (os, "popen")):
        monkeypatch.setattr(owner, name, refuse)
    write(tree / "proc" / "meminfo", "MemTotal: 1 kB\n")
    assert hardware.detect().ram_total == 1024


def test_the_module_imports_no_desktop_library_and_no_process_module():
    tree = ast.parse(Path(hardware.__file__).read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert not imported & {"gi", "subprocess", "ctypes", "pynvml"}


def test_detect_never_raises_whatever_breaks(monkeypatch):
    monkeypatch.setattr(hardware, "_gpus", lambda: 1 / 0)
    found = hardware.detect()
    assert found == hardware.Hardware(None, None, None, None, ())


def test_the_answer_is_frozen():
    with pytest.raises(Exception):
        hardware.Hardware(None, None, None, None).cpu_name = "x"

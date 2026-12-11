"""The optional NVIDIA engine: the same pinned llama.cpp, built for CUDA, with NVIDIA's
runtime. Offered only where an NVIDIA card has a driver new enough for it, and used only
if it then measures faster than the standard engine on the same card."""
from __future__ import annotations

import os
import re
import shutil
import tarfile
from pathlib import Path

from . import devices, layout


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def available(root: Path = Path("/"), arch: str | None = None) -> str:
    """"" when the NVIDIA engine can be offered here, else why it is not."""
    lock = layout.lock()
    if not lock.cuda_assets(arch or layout.arch()):
        return "There is no NVIDIA engine for this kind of processor."
    driver = devices.nvidia_driver(root)
    if not driver:
        return "No NVIDIA card with NVIDIA's own driver was found."
    if _version(driver) < _version(lock.cuda_min_driver):
        return f"The NVIDIA driver here is {driver}; this needs {lock.cuda_min_driver} or newer."
    return ""


def folder() -> Path:
    return layout.data_dir() / f"cuda-{layout.lock().engine_tag}"


def remove_old() -> None:
    """The ones that belonged to earlier versions of Harbor's engine."""
    for found in layout.data_dir().glob("cuda-*"):
        if found != folder() and found.is_dir() and not found.is_symlink():
            shutil.rmtree(found, ignore_errors=True)


def server() -> Path | None:
    path = folder() / "llama-server"
    return path if path.is_file() else None


def files() -> list:
    cache = layout.data_dir() / "downloads"
    return [(asset, cache / asset.name) for asset in layout.lock().cuda_assets(layout.arch())]


# What is kept of the two archives: the server and what it loads, by name, as for the packaged
# engine (linux/packaging/engine_files.py). The rest is never written to the disk: some twenty
# other programs, among them llama-connect and ggml-rpc-server, which open this computer to
# others, and libggml-rpc.so. A new engine tag needs these names looked up again.
_NEEDED = {"LICENSE", "llama-server", "libllama-server-impl.so", "libllama-common.so.1", "libllama-common.so.1.1.1",
           "libllama.so.1", "libllama.so.1.1.1", "libmtmd.so.1", "libmtmd.so.1.1.1", "libggml.so.1", "libggml.so.1.2.0",
           "libggml-base.so.1", "libggml-base.so.1.2.0", "libggml-cuda.so",
           *(f"libggml-cpu-{name}.so" for name in (
               "x64", "sse42", "sandybridge", "ivybridge", "piledriver", "haswell", "alderlake", "skylakex",
               "cannonlake", "cascadelake", "icelake", "cooperlake", "zen4", "sapphirerapids"))}
_NVIDIA = re.compile(r"lib(cudart|cublas|cublasLt)\.so(\.\d+)+")


def unpack(archives: list[Path], target: Path) -> None:
    """Both archives hold one folder each; their contents end up side by side, where the
    engine looks for its libraries. Only the server and what it loads.
    Moved into place only when complete."""
    staging = target.with_name(target.name + ".new")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=0o700, parents=True)
    try:
        for archive in archives:
            with tarfile.open(archive) as source:
                for member in source:
                    parts = Path(member.name).parts
                    inside = parts[1:] if len(parts) > 1 else parts
                    if member.isdir() or not inside:
                        continue
                    member.name = str(Path(*inside))
                    if member.islnk():
                        link = Path(member.linkname).parts
                        member.linkname = str(Path(*(link[1:] if len(link) > 1 else link)))
                    # "data": no absolute paths, nothing outside the folder, no devices. Asked of
                    # every file, so that an archive with a bad one is refused whole.
                    tarfile.data_filter(member, str(staging))
                    if member.name in _NEEDED or _NVIDIA.fullmatch(member.name):
                        source.extract(member, staging, filter="data")
        here = {path.name for path in staging.iterdir() if path.is_file()}      # a link to nothing is not a file
        runtime = {match[1] for name in here if (match := _NVIDIA.fullmatch(name))}
        if _NEEDED - here or runtime != {"cudart", "cublas", "cublasLt"}:
            raise RuntimeError("The NVIDIA engine's files are incomplete.")
        shutil.rmtree(target, ignore_errors=True)
        os.replace(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def finish() -> None:
    """After the download: unpack, then drop the archives (over 800 MB)."""
    pairs = files()
    unpack([dest for _, dest in pairs], folder())
    from .downloads import remove
    remove(pairs)


def uninstall() -> None:
    shutil.rmtree(folder(), ignore_errors=True)
    from .downloads import remove
    remove(files())

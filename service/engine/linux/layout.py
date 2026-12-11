"""Where the Linux engine, its models and its runtime files are.

The shell package (linux/harbor_shell) already knows the install's layout, the pinned
lock and the resumable download, using the standard library only. It sits beside the
backend, in the package and in a source checkout alike, so it is loaded from there:
the two halves can then never disagree about a path or a hash.
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from functools import lru_cache
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3]
# sun_path is 108 bytes with its terminator; llama-server cannot bind a longer one.
SOCKET_PATH_LIMIT = 107


# Set by `harbor doctor` in its own process: nothing is created, changed or stamped.
only_looking = False


class LayoutError(RuntimeError):
    """The engine's files or folders are missing or unsafe to use."""


@lru_cache(maxsize=None)
def _shell_package():
    for folder in (_BACKEND.parent / "shell", _BACKEND / "linux"):
        init = folder / "harbor_shell" / "__init__.py"
        if init.is_file():
            break
    else:
        raise LayoutError("Harbor's files are incomplete (harbor_shell is missing). Install Harbor again.")
    found = sys.modules.get("harbor_shell")
    if found is None:
        spec = importlib.util.spec_from_file_location("harbor_shell", init,
                                                      submodule_search_locations=[str(init.parent)])
        found = importlib.util.module_from_spec(spec)
        sys.modules["harbor_shell"] = found
        spec.loader.exec_module(found)
    return found


def shell(name: str):
    """A module of the shell package: "paths", "lock" or "fetch"."""
    _shell_package()
    return importlib.import_module(f"harbor_shell.{name}")


@lru_cache(maxsize=None)
def lock():
    return shell("paths").layout().lock()


def server() -> Path:
    return shell("paths").layout().engine_server


def arch() -> str:
    return shell("lock").host_arch()


def models_dir() -> Path:
    return shell("paths").model_dir()


def data_dir() -> Path:
    """The engine's own folder in Harbor's data: choices, measurements, the NVIDIA engine."""
    paths = shell("paths")
    if only_looking:
        return paths.data_root() / "engine"
    paths.close_data_root()
    return paths.private_dir(paths.data_root() / "engine")


def logs_dir() -> Path:
    paths = shell("paths")
    return paths.private_dir(paths.logs_dir())


def run_dir() -> Path:
    """Sockets and the key: 0700, on tmpfs where the session has one."""
    paths = shell("paths")
    return paths.private_dir(paths.runtime_dir() / "engine")


def socket_path(name: str) -> Path:
    path = run_dir() / f"{name}.sock"
    if len(os.fsencode(path)) > SOCKET_PATH_LIMIT:
        raise LayoutError(f"The folder for Harbor's engine socket has too long a path ({path}). "
                          "Set HARBOR_HOME to a shorter one.")
    return path


def model_file(asset) -> Path:
    return models_dir() / asset.name


def installed(asset) -> bool:
    """Whether a pinned file is here and verified. The full hash runs once per file;
    after that a stamp stands in for it (harbor_shell.fetch.verified). When only looking,
    a file of the right size counts, and `checked` says whether it was ever verified."""
    if only_looking:            # doctor's own "Model" row reads the file; once is enough
        path = model_file(asset)
        try:
            return not path.is_symlink() and path.is_file() and path.stat().st_size == asset.size
        except OSError:
            return False
    return shell("fetch").verified(model_file(asset), asset)


def checked(asset) -> bool:
    """Whether an earlier full check of this file is on record. Never reads the file."""
    return shell("fetch").stamped(model_file(asset), asset)

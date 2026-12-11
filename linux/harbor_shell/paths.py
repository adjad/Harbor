"""Where Harbor's data, runtime files and installed pieces live on Linux.

The install is relocatable: every installed path is resolved from this file's own
location, never from the working directory or a fixed prefix.
"""
from __future__ import annotations

import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from .lock import Lock, load


class PathError(RuntimeError):
    pass


def real_home_data(environ=os.environ) -> Path:
    return Path(environ.get("HOME") or Path.home()) / ".moe"


def data_root(environ=os.environ) -> Path:
    """HARBOR_HOME, else ~/.moe: the same rule as service/paths.py."""
    override = environ.get("HARBOR_HOME")
    return Path(override).expanduser().absolute() if override else real_home_data(environ)


def is_real_data_root(environ=os.environ) -> bool:
    """The service's own test (service/identity.py is_sandbox), from outside it."""
    if environ.get("HARBOR_SANDBOX_HOME"):
        return False
    try:
        return data_root(environ).resolve() == real_home_data(environ).resolve()
    except OSError:
        return False


def model_dir(environ=os.environ) -> Path:
    override = environ.get("HARBOR_MODEL_DIR")
    return Path(override).expanduser().absolute() if override else data_root(environ) / "engine" / "models"


def logs_dir(environ=os.environ) -> Path:
    return data_root(environ) / "logs"


def private_dir(path: Path) -> Path:
    """Create `path` (and its parents) and make sure it is a real directory of this
    user that nobody else can enter. An existing one owned by someone else, or a
    symlink, is refused rather than used."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise PathError(f"{path} is not a directory owned by this user")
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)
    return path


def close_data_root(environ=os.environ) -> bool:
    """Create the data root if it is missing and close it to other accounts: no
    permission bit for group or others. True when it is this user's folder and closed.

    The service runs under the user's own umask, so what it creates inside is only as
    private as this folder, and one that already existed may be 0755. False when the
    folder cannot be closed: another user owns it, or its filesystem does not keep
    permissions (FAT, some network mounts). Nothing is refused or raised here; the
    launcher then keeps the service's umask private instead. HARBOR_HOME may name a
    link to a folder on another disk: the folder it leads to is the one checked and
    closed, through one descriptor, so it cannot be swapped in between."""
    root = data_root(environ)
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid():
            return False
        if info.st_mode & 0o077:
            try:
                os.fchmod(fd, stat.S_IMODE(info.st_mode) & 0o700)
            except OSError:
                return False
            info = os.fstat(fd)     # a filesystem may accept the call and keep the old mode
        return not info.st_mode & 0o077
    finally:
        os.close(fd)


def runtime_dir(environ=os.environ) -> Path:
    """$XDG_RUNTIME_DIR/harbor when that directory is this user's own and private
    (systemd's /run/user/<uid>), else $XDG_STATE_HOME/harbor/run. Always mode 0700, never
    in /tmp, and never in the data root: Reset Harbor empties that while the socket and
    the lock here are in use."""
    xdg = environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isabs(xdg):
        try:
            info = os.lstat(xdg)
        except OSError:
            info = None
        if (info is not None and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and not info.st_mode & 0o077):
            return private_dir(Path(xdg) / "harbor")
    state = environ.get("XDG_STATE_HOME")
    base = Path(state) if state and os.path.isabs(state) else (
        Path(environ.get("HOME") or Path.home()) / ".local" / "state")
    return private_dir(base / "harbor" / "run")


def data_lock(environ=os.environ) -> Path:
    """The lock that keeps a data folder to one Harbor, whatever XDG_RUNTIME_DIR says. Beside
    the folder, not in it: Reset Harbor empties the folder, and the vault mounts over it.
    Links are followed first, so two names for one folder share one lock.
    service/linux/data_lock.py works out the same path."""
    root = data_root(environ).resolve()
    return root.with_name(root.name + ".harbor-lock") if root.name else root / ".harbor-lock"


@dataclass(frozen=True)
class Layout:
    """The pieces the launcher runs. `packaged` is False in a source checkout."""
    root: Path
    packaged: bool
    backend_root: Path
    python: Path
    site_packages: Path | None
    engine_dir: Path
    lock_path: Path

    def lock(self) -> Lock:
        return load(self.lock_path)

    @property
    def engine_server(self) -> Path:
        return self.engine_dir / "llama-server"


def _shell_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def layout(environ=os.environ, shell_dir: Path | None = None) -> Layout:
    """Packaged: <root>/lib/harbor/shell/harbor_shell. Source checkout: <repo>/linux/harbor_shell,
    where the engine directory must be named by HARBOR_ENGINE_DIR (nothing is unpacked
    into the repository)."""
    shell = (shell_dir or _shell_dir()).resolve()
    lib = shell.parent
    if shell.name == "shell" and lib.name == "harbor" and (lib / "backend" / "service").is_dir():
        root = lib.parent.parent
        return Layout(root=root, packaged=True, backend_root=lib / "backend",
                      python=lib / "python" / "bin" / "python3", site_packages=lib / "site-packages",
                      engine_dir=lib / "engine", lock_path=root / "share" / "harbor" / "engine.lock.json")
    if shell.name == "linux" and (lib / "service").is_dir():
        engine = environ.get("HARBOR_ENGINE_DIR")
        return Layout(root=lib, packaged=False, backend_root=lib, python=Path(sys.executable),
                      site_packages=None,
                      engine_dir=Path(engine).expanduser().absolute() if engine else lib / "linux" / "engine-not-set",
                      lock_path=shell / "engine.lock.json")
    raise PathError(f"cannot find Harbor's files around {shell}")


def model_path(lock: Lock, environ=os.environ) -> Path:
    return model_dir(environ) / lock.model_asset().name

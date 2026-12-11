"""One Harbor per data folder.

Harbor's card takes this lock before it starts anything and hands it to the service
(linux/harbor_shell/launcher.py), so it is held until both have ended. The runtime folder's
lock can't do this: that folder depends on XDG_RUNTIME_DIR, so two Harbors can have
different ones and the same data.

The file is beside the data folder, not in it: Reset Harbor empties the folder, and the
vault mounts over it.

Standard library only: the entry point imports this before anything else is loaded.
"""
from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path

# Used instead where this person can't write beside the data folder, such as a disk of its
# own. Reset Harbor keeps it.
INNER_LOCK = ".harbor-lock"
_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
_held: dict[str, int] = {}


def lock_path(home: Path) -> Path:
    """The same path as linux/harbor_shell/paths.data_lock."""
    root = Path(os.path.abspath(home)).resolve()
    return root.with_name(root.name + ".harbor-lock") if root.name else root / ".harbor-lock"


def _home() -> Path:
    from service.paths import moe_dir
    return moe_dir()


def _open(home: Path) -> int:
    try:
        return os.open(lock_path(home), _FLAGS, 0o600)
    except OSError as error:
        if error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise
        return os.open(Path(home).resolve() / INNER_LOCK, _FLAGS, 0o600)


def adopt(fd: int) -> None:
    """Keep the lock the card handed over. OSError unless it is this data folder's lock and
    nobody else has it."""
    home = _home()
    os.set_inheritable(fd, False)               # nothing this service runs may hold it
    mine = _open(home)
    try:
        if not os.path.samestat(os.fstat(fd), os.fstat(mine)):
            raise OSError("not this data folder's lock")
    finally:
        os.close(mine)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)      # already ours: the card's lock is this one
    _held[str(lock_path(home))] = fd


def hold(home: Path | None = None) -> bool:
    """Whether this process has the data folder's lock, taking it when nobody does. False when
    another Harbor has it, or when that can't be told."""
    home = _home() if home is None else Path(home)
    key = str(lock_path(home))
    if key in _held:
        return True
    try:
        fd = _open(home)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _held[key] = fd
    return True

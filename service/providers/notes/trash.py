"""The freedesktop.org Trash specification, in plain Python.

The service has no GLib, so this writes the layout itself: the file goes to
<trash>/files and a .trashinfo describing it to <trash>/info. The .trashinfo is
created first with O_EXCL, which is what keeps two programs from taking one
name. A file is only ever moved with rename(2) inside one filesystem; if no
trash on that filesystem works, trash() refuses. It never unlinks and never
copies and deletes.
"""
from __future__ import annotations

import errno
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_from_bytes

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class TrashRefused(Exception):
    """No trash could take the file; nothing was moved."""


@dataclass(frozen=True)
class Trashed:
    original: str
    trash_dir: str
    stored_name: str
    info_path: str


def _home_trash() -> str:
    data = os.environ.get("XDG_DATA_HOME", "")
    base = data if data and os.path.isabs(data) else str(Path.home() / ".local" / "share")
    return os.path.join(base, "Trash")


def _topdir(parent: str) -> str:
    """The mount point of the filesystem holding `parent`."""
    path = os.path.realpath(parent)
    dev = os.stat(path).st_dev
    while path != os.sep:
        up = os.path.dirname(path)
        if os.path.ismount(path) or os.stat(up).st_dev != dev:
            return path
        path = up
    return os.sep


def _dev(path: str) -> int:
    return os.stat(path).st_dev


def _ensure_dir(path: str, follow_ok: bool) -> None:
    """A directory we own at `path`, made 0700 when missing."""
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(path) if not follow_ok else os.stat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise TrashRefused("not a directory of ours")


def _candidates(parent: str, file_dev: int) -> list[tuple[str, str | None]]:
    """(trash dir, topdir or None for the home trash), best first."""
    out: list[tuple[str, str | None]] = []
    home = _home_trash()
    try:
        os.makedirs(os.path.dirname(home), mode=0o700, exist_ok=True)
        _ensure_dir(home, follow_ok=True)
        if _dev(home) == file_dev:
            out.append((home, None))
            return out
    except (OSError, TrashRefused):
        pass
    top = _topdir(parent)
    uid = os.getuid()
    shared = os.path.join(top, ".Trash")
    try:
        st = os.lstat(shared)
        if stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode) and st.st_mode & stat.S_ISVTX:
            out.append((os.path.join(shared, str(uid)), top))
    except OSError:
        pass
    out.append((os.path.join(top, f".Trash-{uid}"), top))
    return out


def _info_text(path_for_info: str, when: float) -> bytes:
    encoded = quote_from_bytes(os.fsencode(path_for_info), safe="/")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(when))
    return f"[Trash Info]\nPath={encoded}\nDeletionDate={stamp}\n".encode("ascii")


def _alternatives(name: str):
    stem, ext = os.path.splitext(name)
    yield name
    for n in range(2, 1000):
        yield f"{stem} {n}{ext}"


def _try_one(dfd: int, name: str, parent: str, trash_dir: str, top: str | None,
             file_dev: int) -> Trashed:
    if top is not None:
        try:
            os.mkdir(trash_dir, 0o700)
        except FileExistsError:
            pass
        st = os.lstat(trash_dir)
        if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode) or st.st_uid != os.getuid():
            raise TrashRefused("unsafe trash directory")
    for sub in ("files", "info"):
        _ensure_dir(os.path.join(trash_dir, sub), follow_ok=top is None)
    tfd = os.open(trash_dir, _DIR if top is not None else os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        files_fd = os.open("files", _DIR, dir_fd=tfd)
        info_fd = os.open("info", _DIR, dir_fd=tfd)
    finally:
        os.close(tfd)
    try:
        if os.fstat(files_fd).st_dev != file_dev:
            raise TrashRefused("trash is on another filesystem")
        absolute = os.path.join(parent, name)
        recorded = absolute if top is None else os.path.relpath(absolute, top)
        for stored in _alternatives(name):
            if len(os.fsencode(stored)) > 240:
                raise TrashRefused("name too long")
            try:
                os.stat(stored, dir_fd=files_fd, follow_symlinks=False)
                continue
            except FileNotFoundError:
                pass
            info_name = stored + ".trashinfo"
            try:
                ifd = os.open(info_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                              | os.O_CLOEXEC, 0o600, dir_fd=info_fd)
            except FileExistsError:
                continue
            try:
                try:
                    os.write(ifd, _info_text(recorded, time.time()))
                    os.fsync(ifd)
                finally:
                    os.close(ifd)
                os.rename(name, stored, src_dir_fd=dfd, dst_dir_fd=files_fd)
            except OSError as e:
                try:
                    os.unlink(info_name, dir_fd=info_fd)
                except OSError:
                    pass
                if e.errno == errno.EXDEV:
                    raise TrashRefused("trash is on another filesystem") from e
                raise TrashRefused(str(e)) from e
            return Trashed(absolute, trash_dir, stored, os.path.join(trash_dir, "info", info_name))
        raise TrashRefused("too many files with that name in the trash")
    finally:
        os.close(files_fd)
        os.close(info_fd)


def trash_at(dfd: int, name: str, parent: str) -> Trashed:
    """Trash `name` inside the directory open as `dfd` (whose real path is
    `parent`). The name is never resolved through a link."""
    if not name or name in (".", "..") or "/" in name or "\x00" in name:
        raise TrashRefused("bad name")
    try:
        st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    except OSError as e:
        raise TrashRefused("the file is gone") from e
    parent = os.path.realpath(parent)
    last: Exception | None = None
    for trash_dir, top in _candidates(parent, st.st_dev):
        try:
            return _try_one(dfd, name, parent, trash_dir, top, st.st_dev)
        except (OSError, TrashRefused) as e:
            last = e
    raise TrashRefused("There is no Trash folder Harbor can use for that file, so it was not "
                       "moved." + (f" ({last})" if last else ""))


def trash(path: str | os.PathLike) -> Trashed:
    """Move the file or folder at the absolute `path` to the Trash. A link as
    the last component is trashed itself, not what it points to."""
    p = os.fspath(path)
    if not os.path.isabs(p):
        raise TrashRefused("the path must be absolute")
    name = os.path.basename(p.rstrip(os.sep))
    parent = os.path.realpath(os.path.dirname(p.rstrip(os.sep)) or os.sep)
    try:
        dfd = os.open(parent, _DIR)
    except OSError as e:
        raise TrashRefused("the folder can't be opened") from e
    try:
        return trash_at(dfd, name, parent)
    finally:
        os.close(dfd)

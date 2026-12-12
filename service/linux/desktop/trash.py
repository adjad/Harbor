"""Moving a file to the desktop's Trash, as the freedesktop Trash specification 1.0 says.

Pure Python, no `gio`: the same Trash the file manager shows, on the same disk as the file.
Nothing is copied or deleted; the file is renamed into the Trash, and when that can't be done
it stays where it was.
"""
from __future__ import annotations

import errno
import os
import secrets
import stat
import time
from pathlib import Path
from urllib.parse import quote

from service.file_organization import atomic_move_no_replace
from service.linux.desktop import folders

_MAX_NAME = 200      # bytes; leaves room for ".trashinfo" under the 255-byte name limit


class _Said(OSError):
    """An error whose text is already a sentence for the person."""


def _say(name: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in name)[:80]


def _data_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME", "")
    return Path(base) if base and os.path.isabs(base) else Path.home() / ".local" / "share"


def _private_dir(path: Path) -> Path:
    """Make `path` (0700) if it is missing; refuse a link or another person's folder."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise _Said(errno.EPERM, f"{path} is not a Trash folder of yours")
    return path


def _mount_point(path: Path) -> Path:
    while not os.path.ismount(path):
        path = path.parent
    return path


def _top_trash(top: Path) -> Path:
    """$topdir/.Trash/$uid when .Trash is a real, sticky folder, else $topdir/.Trash-$uid."""
    uid = str(os.getuid())
    shared = top / ".Trash"
    try:
        info = shared.lstat()
        if stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX:
            return _private_dir(shared / uid)
    except OSError:
        pass
    try:
        return _private_dir(top / f".Trash-{uid}")
    except OSError as exc:
        raise _Said(exc.errno, "There is no place for a Trash on that disk that Harbor "
                      "may write to, so nothing was moved.") from exc


def _trash_for(item: Path, item_dev: int) -> tuple[Path, Path | None]:
    """(the Trash folder, the top folder its paths are relative to or None for home's)."""
    home_trash = _data_home() / "Trash"
    anchor = home_trash
    while not anchor.exists():
        anchor = anchor.parent
    if os.stat(anchor).st_dev == item_dev:
        return _private_dir(home_trash), None
    top = _mount_point(item.parent)
    return _top_trash(top), top


def _refuse(item: Path) -> None:
    home = Path(os.path.realpath(Path.home()))
    name = _say(item.name)
    if item == item.parent or item == home or home.is_relative_to(item):
        raise _Said(errno.EPERM, "Harbor won't move your home folder or a folder holding it "
                      "to the Trash.")
    for real in folders.user_folders().values():
        if os.path.realpath(real) == str(item):
            raise _Said(errno.EPERM, f"{name} is one of your main folders, so Harbor won't "
                          "move it to the Trash.")
    if os.path.ismount(item):
        raise _Said(errno.EPERM, f"{name} is a separate disk, so Harbor won't move it to "
                      "the Trash.")
    own = Path(os.path.realpath(_data_home() / "Trash"))
    if item == own or item.is_relative_to(own) or (
            item.name.startswith(".Trash") and os.path.ismount(item.parent)):
        raise _Said(errno.EPERM, f"{name} is already in the Trash.")


def _short(name: str) -> str:
    raw = os.fsencode(name)
    if len(raw) <= _MAX_NAME:
        return name
    cut = raw[:_MAX_NAME]
    for _ in range(4):
        try:
            return cut.decode()
        except UnicodeDecodeError:
            cut = cut[:-1]
    return os.fsdecode(cut)


def _candidates(name: str):
    name = _short(name)
    yield name
    stem, dot, ext = name.rpartition(".") if "." in name[1:] else (name, "", "")
    for n in range(2, 200):
        yield f"{stem}.{n}{dot}{ext}"
    while True:
        yield f"{stem}.{secrets.token_hex(4)}{dot}{ext}"


def _info_text(item: Path, top: Path | None) -> bytes:
    shown = item if top is None else item.relative_to(top)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    return (f"[Trash Info]\nPath={quote(os.fsencode(shown))}\nDeletionDate={stamp}\n").encode()


def _reserve(info_dir: Path, files_dir: Path, name: str, text: bytes) -> tuple[str, Path]:
    """Create the .trashinfo for the first free name, exclusively, and return both."""
    for candidate in _candidates(name):     # never ends: the last names are random
        info = info_dir / f"{candidate}.trashinfo"
        try:
            fd = os.open(info, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            continue
        try:
            os.write(fd, text)
        except OSError:
            os.close(fd)
            info.unlink(missing_ok=True)
            raise
        os.close(fd)
        if os.path.lexists(files_dir / candidate):     # a leftover with no .trashinfo
            info.unlink(missing_ok=True)
            continue
        return candidate, info


def _plain(exc: OSError, name: str) -> OSError:
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        why = "Harbor isn't allowed to change the folder it is in"
    elif exc.errno == errno.EXDEV:
        why = "it is on a different disk than its Trash"
    elif exc.errno == errno.ENOTSUP:
        why = str(exc.strerror)
    else:
        why = exc.strerror or "the move failed"
    return OSError(exc.errno, f"{name} was not moved to the Trash: {why}.")


def trash(path: str | os.PathLike) -> Path | None:
    """Move one file or folder to the Trash and return where it is now; None when the path
    was already gone. Raises OSError with a sentence for the person when it can't be done."""
    given = Path(os.path.abspath(os.path.expanduser(path)))
    item = Path(os.path.realpath(given.parent)) / given.name
    name = _say(item.name)
    try:
        info = item.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _plain(exc, name) from exc
    _refuse(item)
    try:
        trash_dir, top = _trash_for(item, info.st_dev)
        files_dir = _private_dir(trash_dir / "files")
        info_dir = _private_dir(trash_dir / "info")
    except OSError as exc:
        raise exc if isinstance(exc, _Said) else _plain(exc, name)
    text = _info_text(item, top)
    src = os.open(item.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        dst = os.open(files_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            while True:
                chosen, info_file = _reserve(info_dir, files_dir, item.name, text)
                try:
                    atomic_move_no_replace(src, item.name, dst, chosen)
                except FileExistsError:                 # lost a race for the name
                    info_file.unlink(missing_ok=True)
                    continue
                except OSError as exc:
                    info_file.unlink(missing_ok=True)
                    raise _plain(exc, name) from exc
                return files_dir / chosen
        finally:
            os.close(dst)
    finally:
        os.close(src)

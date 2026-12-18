"""Notes on Linux: Markdown files in folders the person chose.

Nothing here follows a link out of a chosen folder. Every read, write and
trash starts from a directory file descriptor of the root and opens each
component with O_NOFOLLOW, so a symlink swapped in at any moment is refused
rather than followed. Symlinked files and folders inside the root are skipped
when reading too.
"""
from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from service.paths import MOE_DIR, private_write_bytes

EXTENSIONS = (".md", ".markdown", ".txt")
MAX_FILE_BYTES = 2 * 1024 * 1024
KEEP_NEWEST = 500
FIND_LIMIT = 2000
HEAD_BYTES = 64 * 1024
MAX_ROOTS = 8
_MAX_ENTRIES = 200_000
_MAX_DEPTH = 24
_SKIP_DIRS = frozenset({"node_modules"})

NOT_SET = "notes_folder_not_set"
UNREADABLE = "notes_folder_unreadable"
NOT_SET_SENTENCE = "No notes folder is chosen. Choose a notes folder in Settings and I can read and add notes there."
UNREADABLE_SENTENCE = ("Harbor can't open your notes folder. Check that it still exists, "
                       "or choose it again in Settings.")

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
_FILE_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_FS, _RS = "\x01", "\x02"

_settings_lock = threading.Lock()
_read_lock = threading.Lock()


class NotesFolderError(Exception):
    """Something to tell the person, in a whole sentence."""


class NotWritten(NotesFolderError):
    """Provably nothing on disk changed."""


class WriteUnknown(NotesFolderError):
    """A write may have happened; the result could not be confirmed."""


class FolderMissing(NotesFolderError):
    pass


class _Unsafe(Exception):
    """A link, a swapped component or an odd file where a plain one was expected."""


# ---------------------------------------------------------------- settings

def _settings_path() -> Path:
    return Path(MOE_DIR) / "notes" / "settings.json"


def load_settings() -> dict:
    """{"roots": [...], "default": path}; an unreadable file is no folder."""
    try:
        data = json.loads(_settings_path().read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    roots_: list[str] = []
    if isinstance(data.get("roots"), list):
        for r in data["roots"]:
            if isinstance(r, str) and os.path.isabs(r) and "\x00" not in r and r not in roots_:
                roots_.append(r)
    roots_ = roots_[:MAX_ROOTS]
    default = data.get("default")
    if default not in roots_:
        default = roots_[0] if roots_ else ""
    return {"roots": roots_, "default": default}


def _save_settings(roots_: list[str], default: str) -> None:
    path = _settings_path()
    os.makedirs(path.parent, mode=0o700, exist_ok=True)
    private_write_bytes(path, json.dumps({"roots": roots_, "default": default},
                                         ensure_ascii=False, indent=1).encode("utf-8"))


def roots() -> list[str]:
    return load_settings()["roots"]


def default_root() -> str:
    return load_settings()["default"]


def _inside(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _forbidden_place(resolved: str) -> None:
    """Refuse the places a notes folder must never be."""
    home = os.path.realpath(Path.home())
    if resolved == os.sep or resolved == home or _inside(home, resolved):
        raise NotesFolderError("Choose a folder inside your home folder, not the whole home folder.")
    state = os.path.realpath(MOE_DIR)
    if _inside(resolved, state) or _inside(state, resolved):
        raise NotesFolderError("Harbor keeps its own files there. Choose another folder.")
    if _inside(resolved, home):
        first = os.path.relpath(resolved, home).split(os.sep, 1)[0]
        if first.startswith("."):
            raise NotesFolderError("Choose a folder that isn't hidden or inside a hidden folder.")


def check_root(path: str, existing: list[str] | tuple[str, ...] = ()) -> str:
    """The resolved path of a folder that is safe to use as a notes folder."""
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise NotesFolderError("Choose a folder by its full path.")
    if not os.path.isabs(path):
        raise NotesFolderError("Choose a folder by its full path, starting with /.")
    resolved = os.path.realpath(path)
    try:
        st = os.lstat(resolved)
    except OSError:
        raise NotesFolderError("That folder doesn't exist.") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise NotesFolderError("That isn't a folder.")
    _forbidden_place(resolved)
    if st.st_uid != os.getuid():
        raise NotesFolderError("That folder belongs to another user. Choose one of your own.")
    for other in existing:
        o = os.path.realpath(other)
        if o != resolved and (_inside(resolved, o) or _inside(o, resolved)):
            raise NotesFolderError("That folder overlaps one you already chose.")
    return resolved


def _create_folder(path: str) -> str | None:
    """Make the last component of `path` when its parent is a usable place.
    Returns the path made, or None when the folder already exists."""
    if os.path.lexists(path):
        return None
    base = os.path.basename(path.rstrip(os.sep))
    if not _valid_part(base):
        raise NotesFolderError("Choose a folder name that doesn't start with a dot.")
    parent = os.path.realpath(os.path.dirname(path.rstrip(os.sep)) or os.sep)
    try:
        st = os.lstat(parent)
    except OSError:
        raise NotesFolderError("The folder to put it in doesn't exist.") from None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise NotesFolderError("Harbor can only create a folder inside one of your own folders.")
    target = os.path.join(parent, base)
    _forbidden_place(target)
    try:
        os.mkdir(target, 0o755)
    except OSError:
        raise NotesFolderError("Harbor couldn't create that folder.") from None
    return target


def add_root(path: str, create: bool = False) -> str:
    """Validate, save and make `path` the default folder. Returns the stored path."""
    with _settings_lock:
        settings = load_settings()
        existing = list(settings["roots"])
        made = None
        if create and isinstance(path, str) and os.path.isabs(path) and "\x00" not in path:
            made = _create_folder(path)
        try:
            resolved = check_root(path, existing)
            if resolved not in existing and len(existing) >= MAX_ROOTS:
                raise NotesFolderError(f"You can choose up to {MAX_ROOTS} notes folders.")
        except NotesFolderError:
            if made:
                try:
                    os.rmdir(made)
                except OSError:
                    pass
            raise
        if resolved not in existing:
            existing.append(resolved)
        _save_settings(existing, resolved)
        return resolved


def remove_root(path: str) -> bool:
    """Forget a folder. Its files are never touched."""
    with _settings_lock:
        settings = load_settings()
        gone = {path, os.path.realpath(path)} if isinstance(path, str) and path else set()
        keep = [r for r in settings["roots"] if r not in gone]
        if len(keep) == len(settings["roots"]):
            return False
        default = settings["default"] if settings["default"] in keep else (keep[0] if keep else "")
        _save_settings(keep, default)
        return True


# --------------------------------------------------------- safe descent

def _valid_part(part: str) -> bool:
    return bool(part) and part not in (".", "..") and "/" not in part \
        and "\x00" not in part and not part.startswith(".")


def _open_root(root: str) -> int:
    try:
        fd = os.open(root, _DIR_FLAGS)
    except OSError as e:
        raise NotesFolderError(UNREADABLE_SENTENCE) from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            raise NotesFolderError(UNREADABLE_SENTENCE)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_chain(root_fd: int, parts: tuple[str, ...]) -> int:
    """A new fd for root/parts, each component opened without following a link."""
    fd = os.dup(root_fd)
    try:
        for part in parts:
            if not _valid_part(part):
                raise _Unsafe(part)
            nxt = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except OSError as e:
        os.close(fd)
        raise _Unsafe(str(e)) from e
    except BaseException:
        os.close(fd)
        raise
    return fd


def _open_regular(dfd: int, name: str, flags: int = os.O_RDONLY) -> tuple[int, os.stat_result]:
    if not _valid_part(name):
        raise _Unsafe(name)
    try:
        fd = os.open(name, flags | _FILE_FLAGS, dir_fd=dfd)
    except OSError as e:
        raise _Unsafe(str(e)) from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _Unsafe(name)
    except BaseException:
        os.close(fd)
        raise
    return fd, st


def _read_all(fd: int, limit: int) -> bytes:
    chunks, total = [], 0
    while total <= limit:
        chunk = os.read(fd, min(1 << 16, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


# -------------------------------------------------------------- reading

@dataclass(frozen=True)
class NoteRef:
    root: str
    parts: tuple[str, ...]
    name: str
    title: str
    folder: str
    mtime: float
    body: str = field(default="", compare=False, repr=False)

    @property
    def path(self) -> str:
        return os.path.join(self.root, *self.parts, self.name)


def _display(text: str) -> str:
    """Text safe to hand on: valid UTF-8 and free of the record separators."""
    text = text.encode("utf-8", "replace").decode("utf-8", "replace")
    return text.replace(_FS, "").replace(_RS, "")


def _folder_label(root: str, parts: tuple[str, ...], all_roots: list[str]) -> str:
    rel = "/".join(parts)
    if len(all_roots) > 1:
        return _display("/".join(p for p in (os.path.basename(root), rel) if p))
    return _display(rel)


def _scan(dfd: int, parts: tuple[str, ...], files: list, dirs: list, seen: list, depth: int = 0) -> None:
    if depth > _MAX_DEPTH:
        return
    try:
        names = os.listdir(dfd)
    except OSError:
        return
    for name in names:
        seen[0] += 1
        if seen[0] > _MAX_ENTRIES:
            return
        if name.startswith(".") or name in _SKIP_DIRS:
            continue
        try:
            st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            try:
                sub = os.open(name, _DIR_FLAGS, dir_fd=dfd)
            except OSError:
                continue
            try:
                s2 = os.fstat(sub)
                if (s2.st_ino, s2.st_dev) != (st.st_ino, st.st_dev):
                    continue
                dirs.append(parts + (name,))
                _scan(sub, parts + (name,), files, dirs, seen, depth + 1)
            finally:
                os.close(sub)
        elif stat.S_ISREG(st.st_mode) and name.lower().endswith(EXTENSIONS) \
                and st.st_size <= MAX_FILE_BYTES:
            files.append((st.st_mtime, parts, name))


def _scan_root(root: str) -> tuple[list, list]:
    rfd = _open_root(root)
    try:
        files: list = []
        dirs: list = []
        _scan(rfd, (), files, dirs, [0])
        return files, dirs
    finally:
        os.close(rfd)


def _split_front_matter(text: str) -> str:
    if text.startswith("---\n") or text.startswith("---\r\n"):
        lines = text.split("\n")
        for i in range(1, min(len(lines), 300)):
            if lines[i].strip() in ("---", "..."):
                return "\n".join(lines[i + 1:])
    return text


_H1 = re.compile(r"^#[ \t]+(.+?)[ \t]*$")
_FENCE = re.compile(r"^\s*(```|~~~)")


def _first_h1(text: str) -> str:
    fenced = False
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _H1.match(line)
        if m:
            title = re.sub(r"[ \t]+#+$", "", m.group(1)).strip()
            if title:
                return " ".join(title.split())
    return ""


def _decode(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    return data.decode("utf-8-sig", "replace")


def _stem(name: str) -> str:
    stem, ext = os.path.splitext(name)
    return stem if ext.lower() in EXTENSIONS else name


def _title_for(name: str, text: str) -> str:
    title = _first_h1(_split_front_matter(text)) or _stem(name)
    return _display(" ".join(title.split()))[:300] or _display(_stem(name))


def _read_note(dfd: int, name: str, head_only: bool = False) -> tuple[str, os.stat_result] | None:
    try:
        fd, st = _open_regular(dfd, name)
    except _Unsafe:
        return None
    try:
        data = _read_all(fd, HEAD_BYTES if head_only else MAX_FILE_BYTES)
    except OSError:
        return None
    finally:
        os.close(fd)
    text = _decode(data)
    return None if text is None else (text, st)


def list_notes(limit: int = KEEP_NEWEST, with_body: bool = True,
               roots_: list[str] | None = None, label_roots: list[str] | None = None) -> list[NoteRef]:
    """The `limit` most recently changed notes across the chosen folders."""
    all_roots = roots_ if roots_ is not None else roots()
    labels = label_roots if label_roots is not None else all_roots
    found: list[tuple[float, str, tuple[str, ...], str]] = []
    for root in all_roots:
        try:
            files, _ = _scan_root(root)
        except NotesFolderError:
            continue
        found.extend((m, root, p, n) for m, p, n in files)
    found.sort(key=lambda f: (-f[0], f[1], f[2], f[3]))
    out: list[NoteRef] = []
    by_dir: dict[tuple[str, tuple[str, ...]], int] = {}
    try:
        for mtime, root, parts, name in found[:limit]:
            key = (root, parts)
            if key not in by_dir:
                try:
                    rfd = _open_root(root)
                    try:
                        by_dir[key] = _open_chain(rfd, parts)
                    finally:
                        os.close(rfd)
                except (NotesFolderError, _Unsafe):
                    by_dir[key] = -1
            if by_dir[key] < 0:
                continue
            got = _read_note(by_dir[key], name, head_only=not with_body)
            if got is None:
                continue
            text, st = got
            body = _split_front_matter(text)
            out.append(NoteRef(root, parts, name, _title_for(name, text),
                               _folder_label(root, parts, labels), st.st_mtime,
                               _display(body) if with_body else ""))
    finally:
        for fd in by_dir.values():
            if fd >= 0:
                os.close(fd)
    return out


@dataclass(frozen=True)
class Snapshot:
    available: bool
    raw: str
    reason: str
    reason_kind: str
    count: int
    started: float


def read_snapshot(started: float | None = None) -> Snapshot:
    started = time.time() if started is None else started
    all_roots = roots()
    if not all_roots:
        return Snapshot(False, "", NOT_SET_SENTENCE, NOT_SET, 0, started)
    readable = []
    for root in all_roots:
        try:
            os.close(_open_root(root))
            readable.append(root)
        except NotesFolderError:
            continue
    if not readable:
        return Snapshot(False, "", UNREADABLE_SENTENCE, UNREADABLE, 0, started)
    notes = list_notes(KEEP_NEWEST, True, readable, all_roots)
    raw = _RS.join(f"{n.mtime!r}{_FS}{n.title}{_FS}{n.folder}{_FS}{n.body}" for n in notes)
    return Snapshot(True, raw, "", "", len(notes), started)


def read_and_publish() -> Snapshot:
    """One full read, published to the notes cache. Reads never overlap, so a
    read that starts after a request also finishes after the one before it."""
    from service.tools import notes_tools
    with _read_lock:
        snap = read_snapshot(time.time())
        notes_tools.cache_notes(snap.raw, available=snap.available, reason=snap.reason,
                                snapshot_started_at=snap.started, reason_kind=snap.reason_kind)
    return snap


def quick_state() -> tuple[str, str, str]:
    """("ok" | "unavailable", reason_kind, sentence). One open(); callers cache it."""
    settings = load_settings()
    if not settings["roots"]:
        return "unavailable", NOT_SET, NOT_SET_SENTENCE
    if any(readable(root) for root in settings["roots"]):
        return "ok", "", ""
    return "unavailable", UNREADABLE, UNREADABLE_SENTENCE


def readable(root: str) -> bool:
    try:
        os.close(_open_root(root))
        return True
    except NotesFolderError:
        return False


def signature() -> str:
    """A digest of every directory's modification time under the chosen folders."""
    digest = hashlib.sha256()
    for root in roots():
        try:
            rfd = _open_root(root)
        except NotesFolderError:
            digest.update(b"?" + root.encode("utf-8", "replace"))
            continue
        stack = [(rfd, "", False)]
        count = 0
        try:
            while stack:
                fd, rel, owned = stack.pop()
                try:
                    if count >= _MAX_ENTRIES:
                        continue
                    digest.update(f"{rel}\0{os.fstat(fd).st_mtime_ns}\0".encode("utf-8", "replace"))
                    with os.scandir(fd) as it:
                        for entry in it:
                            count += 1
                            if entry.name.startswith(".") or entry.name in _SKIP_DIRS:
                                continue
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    sub = os.open(entry.name, _DIR_FLAGS, dir_fd=fd)
                                    stack.append((sub, rel + "/" + entry.name, True))
                            except OSError:
                                continue
                except OSError:
                    pass
                finally:
                    if owned:
                        os.close(fd)
        finally:
            for fd, _rel, owned in stack:
                if owned:
                    os.close(fd)
            os.close(rfd)
    return digest.hexdigest()


# --------------------------------------------------------------- finding

def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def find_by_title(title: str, folder: str = "", exact: bool = False) -> list[NoteRef]:
    """Notes whose title contains (or, with `exact`, equals) `title`, ignoring
    case. With `folder`, only notes in that folder."""
    want = _norm(" ".join(title.split()))
    hits = []
    for note in list_notes(FIND_LIMIT, False):
        if folder and _norm(note.folder) != _norm(folder):
            continue
        have = _norm(note.title)
        if (have == want) if exact else (want in have):
            hits.append(note)
    return hits


def folders() -> list[tuple[str, str, tuple[str, ...]]]:
    """(label, root, parts) of every visible folder, the roots themselves first."""
    all_roots = roots()
    out = []
    for root in all_roots:
        try:
            _, dirs = _scan_root(root)
        except NotesFolderError:
            continue
        out.append((_folder_label(root, (), all_roots), root, ()))
        out.extend((_folder_label(root, d, all_roots), root, d) for d in sorted(dirs))
    return out


def resolve_folder(name: str) -> tuple[str, tuple[str, ...], str]:
    """(root, parts, label) for a folder the person named; FolderMissing when
    it doesn't exist. No name is the default folder."""
    default = default_root()
    if not default:
        raise NotesFolderError(NOT_SET_SENTENCE)
    name = (name or "").strip().strip("/")
    all_folders = folders()
    if not name:
        for label, root, parts in all_folders:
            if root == default and not parts:
                return root, parts, label
        raise NotesFolderError(UNREADABLE_SENTENCE)
    for same in (lambda a, b: a == b, lambda a, b: _norm(a) == _norm(b)):
        hits = [f for f in all_folders if f[0] and same(f[0], name)]
        if len(hits) == 1:
            return hits[0][1], hits[0][2], hits[0][0]
    last = [f for f in all_folders if f[2] and _norm(f[2][-1]) == _norm(name)]
    if len(last) > 1:
        last = [f for f in last if f[1] == default]
    if len(last) == 1:
        return last[0][1], last[0][2], last[0][0]
    raise FolderMissing(name)


# --------------------------------------------------------------- writing

_BAD_NAME = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')


def slug(title: str) -> str:
    """A file name stem that keeps the title readable."""
    text = unicodedata.normalize("NFC", " ".join((title or "").split()))
    text = _BAD_NAME.sub("-", text).strip(" .-")
    while len(text.encode("utf-8")) > 120:
        text = text[:-1]
    return text.strip(" .-") or "Untitled"


def _unlink(dfd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=dfd)
    except OSError:
        pass


def _fsync_dir(dfd: int) -> None:
    try:
        os.fsync(dfd)
    except OSError:
        pass


def _write_new_temp(dfd: int, data: bytes, mode: int | None) -> tuple[str, os.stat_result]:
    """`mode` is the note being replaced's; None gives a new note the person's own default
    (their umask, which the system applies: reading it here would change it for a moment in
    every other thread)."""
    tmp = f".harbor-{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600 if mode is not None else 0o666, dir_fd=dfd)
    except OSError as e:
        raise NotWritten("Harbor can't write in that folder, so nothing was saved.") from e
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        if mode is not None:
            os.fchmod(fd, mode)
        os.fsync(fd)
        return tmp, os.fstat(fd)
    except OSError as e:
        _unlink(dfd, tmp)
        raise NotWritten("Harbor couldn't write the file, so nothing was saved.") from e
    finally:
        os.close(fd)


def _renameat2(dfd: int, src: str, dst: str) -> None:
    """RENAME_NOREPLACE: FileExistsError when `dst` exists; NotImplementedError
    where the system call is missing."""
    libc = ctypes.CDLL(None, use_errno=True)
    fn = getattr(libc, "renameat2", None)
    if fn is None:
        raise NotImplementedError
    if fn(dfd, os.fsencode(src), dfd, os.fsencode(dst), 1) != 0:
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise FileExistsError(dst)
        if err in (errno.ENOSYS, errno.EINVAL):
            raise NotImplementedError
        raise OSError(err, os.strerror(err))


def _publish_noreplace(dfd: int, tmp: str, name: str) -> None:
    """Make `tmp` appear as `name` without ever replacing a file already there."""
    try:
        os.link(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
        return
    except FileExistsError:
        raise
    except OSError as e:
        if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS,
                           errno.EMLINK, errno.EXDEV):
            raise NotWritten("Harbor couldn't save the note, so nothing was saved.") from e
    try:
        _renameat2(dfd, tmp, name)
    except FileExistsError:
        raise
    except (NotImplementedError, OSError) as e:
        raise NotWritten("This drive can't save a new note safely, so nothing was saved.") from e


def render_note(title: str, body: str) -> str:
    title = " ".join((title or "").split())
    lines = [ln.rstrip() for ln in (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    out = [f"# {title}"]
    if lines:
        out.append("")
        out.extend(lines)
    return "\n".join(out) + "\n"


@dataclass(frozen=True)
class Created:
    path: str
    name: str
    folder: str


def create(folder: str, title: str, content: str) -> Created:
    """Save `content` as a new <title>.md in `folder` ("" is the default folder)."""
    root, parts, label = resolve_folder(folder)
    data = content.encode("utf-8")
    try:
        rfd = _open_root(root)
    except NotesFolderError as e:
        raise NotWritten(str(e)) from e
    try:
        try:
            dfd = _open_chain(rfd, parts)
        except _Unsafe as e:
            raise NotWritten("That folder isn't a plain folder, so nothing was saved.") from e
        try:
            tmp, tmp_st = _write_new_temp(dfd, data, None)
            final = ""
            try:
                stem = slug(title)
                for n in range(1, 100):
                    candidate = f"{stem}.md" if n == 1 else f"{stem} {n}.md"
                    try:
                        _publish_noreplace(dfd, tmp, candidate)
                        final = candidate
                        break
                    except FileExistsError:
                        continue
                if not final:
                    raise NotWritten("There are too many notes with that name, so nothing was saved.")
            finally:
                _unlink(dfd, tmp)
            _fsync_dir(dfd)
            try:
                fd, st = _open_regular(dfd, final)
                try:
                    back = _read_all(fd, len(data) + 1)
                finally:
                    os.close(fd)
            except (_Unsafe, OSError) as e:
                raise WriteUnknown("I saved the note but couldn't read it back to check it.") from e
            if back != data or (st.st_ino, st.st_dev) != (tmp_st.st_ino, tmp_st.st_dev):
                raise WriteUnknown("I saved the note but what is on disk isn't what I wrote. "
                                   "Look at the notes folder before trying again.")
            return Created(os.path.join(root, *parts, final), final, label)
        finally:
            os.close(dfd)
    finally:
        os.close(rfd)


_ITEM = re.compile(r"^(\s*)([-*+•]|\d{1,9}[.)])(\s+)(\[[ xX]\]\s+)?\S")
_LIST_LINE = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(\S.*)$")


def _ends_in_list(text: str) -> tuple[str, str, str] | None:
    """(indent, marker, checkbox) of the last line when the note ends in a list."""
    lines = text.rstrip().split("\n")
    if sum(1 for ln in lines if _FENCE.match(ln)) % 2:
        return None
    m = _ITEM.match(lines[-1].rstrip("\r")) if lines and lines[-1].strip() else None
    return (m.group(1), m.group(2), "[ ] " if m.group(4) else "") if m else None


def item_text(line: str) -> str:
    m = _LIST_LINE.match(line)
    return (m.group(1) if m else line).strip()


def _appended(content: str, text: str) -> str:
    crlf = content.count("\r\n") > content.count("\n") - content.count("\r\n")
    nl = "\r\n" if crlf else "\n"
    body = content.rstrip(" \t\r\n")
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").split("\n")]
    tail = _ends_in_list(body) if body else None
    if tail:
        indent, marker, box = tail
        number = re.match(r"(\d+)([.)])", marker)
        out = []
        for i, ln in enumerate((ln for ln in lines if ln.strip()), 1):
            mark = f"{int(number.group(1)) + i}{number.group(2)}" if number else marker
            out.append(f"{indent}{mark} {box}{item_text(ln)}")
        return body + nl + nl.join(out) + nl
    block = nl.join(lines)
    return (body + nl + nl if body else "") + block + nl


def append(ref: NoteRef, text: str) -> str:
    """Add `text` to the end of the note in `ref`. Returns the new content."""
    try:
        rfd = _open_root(ref.root)
    except NotesFolderError as e:
        raise NotWritten(str(e)) from e
    try:
        try:
            dfd = _open_chain(rfd, ref.parts)
        except _Unsafe as e:
            raise NotWritten("That note isn't in a plain folder, so nothing was changed.") from e
        try:
            return _append_in(dfd, ref, text)
        finally:
            os.close(dfd)
    finally:
        os.close(rfd)


def _append_in(dfd: int, ref: NoteRef, text: str) -> str:
    if not ref.name.lower().endswith(EXTENSIONS):
        raise NotWritten("That file isn't a note, so nothing was changed.")
    for _attempt in range(2):
        try:
            fd, st0 = _open_regular(dfd, ref.name)
        except _Unsafe as e:
            raise NotWritten("That note is gone or isn't a plain file, so nothing was changed.") from e
        try:
            data = _read_all(fd, MAX_FILE_BYTES)
        except OSError as e:
            raise NotWritten("Harbor couldn't read that note, so nothing was changed.") from e
        finally:
            os.close(fd)
        if st0.st_nlink > 1:
            raise NotWritten("That note file has other links to it, so I won't rewrite it. "
                             "Nothing was changed.")
        if len(data) > MAX_FILE_BYTES:
            raise NotWritten("That note is too large to add to. Nothing was changed.")
        bom = data.startswith(b"\xef\xbb\xbf")
        try:
            content = data[3:].decode("utf-8") if bom else data.decode("utf-8")
        except UnicodeDecodeError:
            raise NotWritten("That note isn't saved as UTF-8 text, so I left it alone.") from None
        if "\x00" in content:
            raise NotWritten("That file isn't plain text, so I left it alone.")
        new = _appended(content, text)
        new_bytes = (b"\xef\xbb\xbf" if bom else b"") + new.encode("utf-8")
        tmp, _ = _write_new_temp(dfd, new_bytes, stat.S_IMODE(st0.st_mode))
        try:
            st1 = os.stat(ref.name, dir_fd=dfd, follow_symlinks=False)
        except OSError:
            _unlink(dfd, tmp)
            raise NotWritten("That note is gone, so nothing was changed.") from None
        before = (st0.st_ino, st0.st_dev, st0.st_mtime_ns, st0.st_size, st0.st_nlink)
        after = (st1.st_ino, st1.st_dev, st1.st_mtime_ns, st1.st_size, st1.st_nlink)
        if before != after or not stat.S_ISREG(st1.st_mode):
            _unlink(dfd, tmp)
            continue
        # A write by another program can still land between the check above and
        # this rename; the window is a few microseconds and cannot be closed
        # without a lock the other programs would have to honour too.
        try:
            os.rename(tmp, ref.name, src_dir_fd=dfd, dst_dir_fd=dfd)
        except OSError as e:
            _unlink(dfd, tmp)
            raise NotWritten("Harbor couldn't save the change, so nothing was changed.") from e
        _fsync_dir(dfd)
        try:
            fd, _st = _open_regular(dfd, ref.name)
            try:
                back = _read_all(fd, len(new_bytes) + 1)
            finally:
                os.close(fd)
        except (_Unsafe, OSError) as e:
            raise WriteUnknown("I added to the note but couldn't read it back to check.") from e
        if back != new_bytes:
            raise WriteUnknown("I added to the note but what is on disk isn't what I wrote. "
                               "Look at it before trying again.")
        return new
    raise NotWritten("That note changed while I was adding to it, twice, so I stopped. "
                     "Nothing was changed; try again in a moment.")


def trash_note(ref: NoteRef):
    """Move the note to the Trash. Returns service.providers.notes.trash.Trashed."""
    from service.providers.notes import trash as trash_mod
    rfd = _open_root(ref.root)
    try:
        try:
            dfd = _open_chain(rfd, ref.parts)
        except _Unsafe as e:
            raise NotesFolderError("That note isn't in a plain folder, so I left it alone.") from e
        try:
            if not _valid_part(ref.name):
                raise NotesFolderError("That isn't a note file, so I left it alone.")
            try:
                st = os.stat(ref.name, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                raise NotesFolderError("That note is already gone.") from None
            if not stat.S_ISREG(st.st_mode):
                raise NotesFolderError("That isn't a plain note file, so I left it alone.")
            return trash_mod.trash_at(dfd, ref.name, os.path.join(ref.root, *ref.parts))
        finally:
            os.close(dfd)
    finally:
        os.close(rfd)


def note_exists(ref: NoteRef) -> bool:
    try:
        rfd = _open_root(ref.root)
    except NotesFolderError:
        return False
    try:
        dfd = _open_chain(rfd, ref.parts)
    except _Unsafe:
        os.close(rfd)
        return False
    try:
        os.stat(ref.name, dir_fd=dfd, follow_symlinks=False)
        return True
    except OSError:
        return False
    finally:
        os.close(dfd)
        os.close(rfd)


# ------------------------------------------------------------ suggestions

_SUGGEST_BASES = ("", "Documents", "Notes", "Obsidian", "Nextcloud")


def _documents_name(home: str) -> str:
    """Documents as this computer calls it ("Dokumente"), where it sits inside the home folder."""
    try:
        from service.linux import dirs
        return os.path.relpath(str(dirs.user_dir("documents")), home).lstrip("./") or "Documents"
    except Exception:  # noqa: BLE001 — the English name is still tried
        return "Documents"


def _children(path: str) -> list[str]:
    try:
        with os.scandir(path) as it:
            return sorted(e.path for e in it
                          if not e.name.startswith(".") and e.is_dir(follow_symlinks=False))[:200]
    except OSError:
        return []


def _vault_kind(path: str) -> str:
    try:
        if stat.S_ISDIR(os.lstat(os.path.join(path, ".obsidian")).st_mode):
            return "obsidian"
    except OSError:
        pass
    try:
        if stat.S_ISREG(os.lstat(os.path.join(path, "logseq", "config.edn")).st_mode):
            return "logseq"
    except OSError:
        pass
    return ""


def suggestions() -> list[dict]:
    """Folders that look like a note vault, by existence checks alone: a
    directory holding .obsidian or logseq/config.edn, at most two levels below
    ~, ~/Documents, ~/Notes, ~/Obsidian or ~/Nextcloud. Contents are never read."""
    home = str(Path.home())
    chosen = roots()
    seen: set[str] = set()
    out: list[dict] = []
    for base in _SUGGEST_BASES:
        if base == "Documents":
            base = _documents_name(home)
        top = os.path.join(home, base) if base else home
        try:
            if stat.S_ISLNK(os.lstat(top).st_mode):
                continue
        except OSError:
            continue
        first = _children(top)
        candidates = ([top] if base else []) + first
        if base:
            for c in first:
                candidates.extend(_children(c))
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            kind = _vault_kind(path)
            if not kind:
                continue
            try:
                resolved = check_root(path, chosen)
            except NotesFolderError:
                continue
            if resolved not in chosen:
                out.append({"path": resolved, "kind": kind})
    return out

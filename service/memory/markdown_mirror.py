"""Mirror memory to a Markdown folder ("Mirror memory to Markdown folder", off by default).

One-way export writes People.md, Projects.md, Preferences.md, Commitments.md and
Index.md into a folder the user chose (default ~/Documents/Harbor Memory). Each
memory is one list line ending in a stable ``<!-- harbor:id=N -->`` comment. Every
file is written to a fresh temporary file in the same folder and moved into place
with os.replace, so a reader never sees half a file.

Optional two-way sync reads the files back before each export:
  * a line whose text changed is the user's correction: FactStore.edit, which pins it;
  * a line that was removed is a Forget: FactStore.delete, which secure-deletes the
    words from the search index and records the suppression.
Lines without a harbor id are left alone. A file that lost most of its lines at once
(emptied, truncated, replaced) forgets nothing; it is written again.

Facts learned from mail are never mirrored: they stay inside Harbor's store (and its
vault), never in a plain folder that a cloud drive may sync.

Every file is opened relative to the folder's own descriptor with O_NOFOLLOW, and
the folder itself is opened with O_NOFOLLOW, so a link planted in the folder (or in
place of it) can't make the mirror read or write any other file. Files must be
regular, owned by the user and singly linked. The mirror keeps no copy of any
memory's text: what it remembers of the last export is hashes.
"""
from __future__ import annotations

import errno
import hashlib
import logging
import os
import re
import secrets
import stat
import threading
import time
from pathlib import Path

from service.memory import overview as O

log = logging.getLogger(__name__)

SETTING = 'markdown_mirror'            # {"enabled", "folder", "two_way", "acknowledged_plaintext"}
STATE = 'markdown_mirror_state'        # {"files": {name: sha256}, "facts": {id: [name, sha256(text)]}}
STATUS = 'markdown_mirror_status'      # {"last_sync", "error", "forgot", "edited", "held"}


def default_folder() -> Path:
    return Path.home() / 'Documents' / 'Harbor Memory'

TITLE = 'Mirror memory to Markdown folder'

# Group -> file. Facts that fit no group go to the Index, under "Other".
FILES = (('people', 'People.md', 'People'), ('work', 'Projects.md', 'Projects & Work'),
         ('preferences', 'Preferences.md', 'Preferences & Habits'),
         ('commitments', 'Commitments.md', 'Commitments & Dates'))
INDEX = 'Index.md'
NAMES = tuple(name for _, name, _ in FILES) + (INDEX,)
GROUP_FILE = {group: name for group, name, _ in FILES} | {'other': INDEX}

MAX_FILE_BYTES = 2 * 1024 * 1024
INTERVAL_S = 30.0
HEADER = ('<!-- Harbor memory mirror. Edit a line to correct a memory; delete a line to forget it '
          '(when two-way sync is on). Keep the harbor:id comment at the end of each line. -->')
VAULT_WARNING = ('HarborVault is on, but this mirror writes your memories as plain text outside the '
                 'encrypted vault. Anyone or anything that can read this folder can read them.')
CLOUD_DRIVE_NOTE = ('If iCloud Drive syncs Desktop and Documents, these files are uploaded to iCloud. '
                    'Facts learned from mail are never mirrored.')

_MARKER = b'<!-- Harbor memory mirror.'
_LINE = re.compile(r'^\s*[-*+]\s+(?P<text>.*?)\s*<!--\s*harbor:id=(?P<id>\d{1,12})\s*-->\s*$')
_lock = threading.RLock()
_thread: threading.Thread | None = None
_stop = threading.Event()


class MirrorRefused(Exception):
    """The folder or a file in it isn't one the mirror may touch (a link, someone else's)."""


# ---------- settings ----------

def settings(store) -> dict:
    raw = store.setting(SETTING, {}) or {}
    folder = raw.get('folder') or str(default_folder())
    return {'enabled': bool(raw.get('enabled')), 'folder': folder, 'two_way': bool(raw.get('two_way')),
            'acknowledged_plaintext': bool(raw.get('acknowledged_plaintext'))}


def status(store) -> dict:
    s = settings(store)
    vault = O.vault_on()
    out = {**s, 'title': TITLE, 'default_folder': str(default_folder()), 'vault': vault,
           'warning': VAULT_WARNING if vault else '', 'note': CLOUD_DRIVE_NOTE,
           'files': list(NAMES), **(store.setting(STATUS, {}) or {})}
    return out


def _harbor_dirs() -> list[Path]:
    from service.config import MOE_DIR
    return [Path(MOE_DIR)]


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def configure(store, *, enabled=None, folder=None, two_way=None, acknowledge_plaintext=False) -> dict:
    """Change the setting. Turning it on while HarborVault is on needs
    `acknowledge_plaintext` (the app shows VAULT_WARNING first). A folder is stored
    resolved; Harbor's own data folder (or anything in it) is refused."""
    with _lock:
        current = settings(store)
        if folder is not None:
            folder = str(folder).strip()
            if not folder or '\x00' in folder:
                raise ValueError('Choose a folder')
            path = Path(os.path.expanduser(folder))
            if not path.is_absolute():
                raise ValueError('Choose a folder by its full path')
            # Resolve the parent (system links such as /var are fine); the folder's own
            # last part is opened with O_NOFOLLOW on every sync.
            path = path.parent.resolve() / path.name
            for harbor in _harbor_dirs():
                harbor = harbor.resolve() if harbor.exists() else harbor
                if _inside(path, harbor) or _inside(harbor, path):
                    raise ValueError("Choose a folder outside Harbor's own data")
            current['folder'] = str(path)
            if current['folder'] != settings(store)['folder']:
                store.set_setting(STATE, {})          # a new folder starts with no export
        if two_way is not None:
            current['two_way'] = bool(two_way)
        if enabled is not None:
            if enabled and O.vault_on() and not (acknowledge_plaintext or current['acknowledged_plaintext']):
                raise PermissionError(VAULT_WARNING)
            current['enabled'] = bool(enabled)
            current['acknowledged_plaintext'] = bool(enabled and (acknowledge_plaintext or current['acknowledged_plaintext']))
            if not enabled:
                store.set_setting(STATE, {})
        store.set_setting(SETTING, current)
    if current['enabled']:
        ensure_running(store)
    return status(store)


# ---------- the folder, safely ----------

def _open_folder(folder: str, *, create: bool) -> int:
    path = Path(folder)
    if create and not os.path.lexists(path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0))
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise MirrorRefused('The mirror folder is a link or not a folder; nothing was read or written') from exc
        raise
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise MirrorRefused('The mirror folder belongs to someone else; nothing was read or written')
    return fd


def _read(dfd: int, name: str) -> bytes | None:
    """A file's bytes, or None when it isn't there. Refuses a link, a non-regular file,
    a hard-linked file and someone else's file (MirrorRefused)."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0)
    try:
        fd = os.open(name, flags, dir_fd=dfd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise MirrorRefused(f'{name} is a link; it was not read') from exc
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise MirrorRefused(f'{name} is not a plain file; it was not read')
        if st.st_nlink != 1 or st.st_uid != os.getuid():
            raise MirrorRefused(f'{name} is linked to another file or owned by someone else; it was not read')
        if st.st_size > MAX_FILE_BYTES:
            raise MirrorRefused(f'{name} is too large to be a memory file; it was not read')
        chunks, size = [], 0
        while size <= MAX_FILE_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        return b''.join(chunks)
    finally:
        os.close(fd)


def _write(dfd: int, name: str, data: bytes) -> None:
    """Write `data` to a new temporary file beside `name`, then os.replace it into place.
    The temporary file is created exclusively (O_EXCL, O_NOFOLLOW), and the rename
    replaces whatever directory entry `name` is (a planted link included) without
    following it, so no other file is ever written."""
    tmp = f'.{name}.harbor-{secrets.token_hex(6)}.tmp'
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
    fd = os.open(tmp, flags, 0o600, dir_fd=dfd)
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=dfd)
        except OSError:
            pass
        raise


# ---------- format ----------

def _escape(text: str) -> str:
    # One line per memory, and no text can carry a harbor:id comment of its own.
    return ' '.join(text.split()).replace('<!--', '&lt;!--').replace('-->', '--&gt;')


def _unescape(text: str) -> str:
    return text.replace('&lt;!--', '<!--').replace('--&gt;', '-->').strip()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _line(fact: dict) -> str:
    return f"- {_escape(fact['text'])} <!-- harbor:id={int(fact['id'])} -->"


def parse(data: bytes) -> dict[int, str]:
    """{id: text} for every harbor line. A repeated id keeps its first line."""
    found: dict[int, str] = {}
    for raw in data.decode('utf-8', errors='replace').splitlines():
        m = _LINE.match(raw)
        if m:
            found.setdefault(int(m.group('id')), _unescape(m.group('text')))
    return found


def _mirrored(store) -> dict[str, list[dict]]:
    """Active facts by file. Mail-learned facts are left out (O._mail_only)."""
    out: dict[str, list[dict]] = {name: [] for name in NAMES}
    for row in store.overview_rows():
        if not row.get('text') or O._mail_only(row):
            continue
        out[GROUP_FILE[O.group_of(row, False)]].append(row)
    return out


def render(by_file: dict[str, list[dict]]) -> dict[str, bytes]:
    files = {}
    for _, name, title in FILES:
        lines = [f'# {title}', '', HEADER, ''] + [_line(f) for f in by_file[name]]
        files[name] = ('\n'.join(lines) + '\n').encode()
    index = ['# Harbor Memory', '', HEADER, '',
             'What Harbor knows about you, mirrored from the Memory window on this Mac.', '']
    index += [f'- [{title}]({name}) · {len(by_file[name])}' for _, name, title in FILES]
    if by_file[INDEX]:
        index += ['', '## Other', ''] + [_line(f) for f in by_file[INDEX]]
    files[INDEX] = ('\n'.join(index) + '\n').encode()
    return files


# ---------- sync ----------

def _import(store, dfd: int, state: dict, result: dict) -> None:
    """Apply the user's edits and removals since the last export. Only facts this
    mirror exported, in the file it put them in, and only while Harbor's copy is
    unchanged since then (otherwise Harbor's newer text wins and is written again)."""
    exported = state.get('facts') or {}
    for name in NAMES:
        try:
            data = _read(dfd, name)
        except MirrorRefused as exc:
            result['skipped'].append(str(exc))     # replaced with Harbor's own file below
            continue
        if data is None or _digest_bytes(data) == (state.get('files') or {}).get(name):
            continue                                   # gone (written again below) or untouched
        lines = parse(data)
        mine = {int(fid): digest for fid, (fname, digest) in exported.items() if fname == name}
        removed = [fid for fid in mine if fid not in lines or not lines[fid]]
        # Emptied, truncated or replaced wholesale (the mirror's own header is gone), or
        # most of its lines gone at once: forget nothing, write it again.
        if removed and (_MARKER not in data or len(removed) > max(3, len(mine) // 2)):
            result['held'].append(name)
            removed = []
        for fid, digest in mine.items():
            current = store.get(fid)
            if not current or current['status'] != 'active' or _digest(current['text']) != digest:
                continue                               # Harbor changed it since: Harbor wins
            if fid in removed:
                if store.delete(fid):
                    result['forgot'] += 1
            elif lines.get(fid) and _digest(lines[fid]) != digest:
                try:
                    if store.edit(fid, lines[fid]):
                        result['edited'] += 1
                except ValueError as exc:
                    result['skipped'].append(f'{name}: {exc}')


def _digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sync(store, *, force: bool = False) -> dict:
    """One pass: read the files back (two-way only), then write them again where they
    differ. Does nothing while the setting is off unless `force`. Never raises for a
    refused file or folder: the error is returned and kept for the setting row."""
    result = {'ok': True, 'forgot': 0, 'edited': 0, 'held': [], 'skipped': [], 'written': [], 'error': ''}
    with _lock:
        s = settings(store)
        if not s['enabled'] and not force:
            return {**result, 'ok': False, 'error': 'The Markdown mirror is off'}
        if s['enabled'] and not s['acknowledged_plaintext'] and O.vault_on():
            # HarborVault was turned on after the mirror: write no plain text until the
            # user says yes again (turn the mirror off and on).
            return _finish(store, {**result, 'ok': False,
                                   'error': VAULT_WARNING + ' Turn the mirror off and on again to confirm.'})
        try:
            dfd = _open_folder(s['folder'], create=True)
        except (MirrorRefused, OSError) as exc:
            return _finish(store, {**result, 'ok': False, 'error': str(exc)})
        try:
            state = store.setting(STATE, {}) or {}
            if s['two_way'] and state:
                _import(store, dfd, state, result)
            by_file = _mirrored(store)
            files = render(by_file)
            new_state = {'files': {}, 'facts': {}}
            for name, data in files.items():
                try:
                    if _read(dfd, name) != data:
                        _write(dfd, name, data)
                        result['written'].append(name)
                except MirrorRefused:
                    # A link or a stranger's file sits at this name: replace the entry
                    # itself (never what it points to) with Harbor's file.
                    _write(dfd, name, data)
                    result['written'].append(name)
                new_state['files'][name] = _digest_bytes(data)
                for fact in by_file[name]:
                    new_state['facts'][str(fact['id'])] = [name, _digest(fact['text'])]
            store.set_setting(STATE, new_state)
        except (MirrorRefused, OSError) as exc:
            result.update(ok=False, error=str(exc))
        finally:
            os.close(dfd)
        return _finish(store, result)


def _finish(store, result: dict) -> dict:
    try:
        store.set_setting(STATUS, {'last_sync': time.time(), 'error': result['error'],
                                   'forgot': result['forgot'], 'edited': result['edited'],
                                   'held': result['held']})
    except Exception:  # noqa: BLE001
        pass
    return result


def after_change(store) -> None:
    """A memory changed in the app: bring the mirror up to date now (when it's on)."""
    try:
        if settings(store)['enabled']:
            sync(store)
    except Exception as exc:  # noqa: BLE001 - the mirror must never break a memory edit
        log.warning('markdown mirror: %s', exc)


# ---------- background ----------

def ensure_running(store) -> None:
    """A daemon thread that syncs every INTERVAL_S while the setting is on, so facts
    learned in the background reach the folder and the user's edits come back."""
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_loop, args=(store,), name='harbor-markdown-mirror', daemon=True)
        _thread.start()


def stop() -> None:
    _stop.set()


def _loop(store) -> None:
    while not _stop.is_set():
        try:
            if not settings(store)['enabled']:
                return
            sync(store)
        except Exception as exc:  # noqa: BLE001
            log.warning('markdown mirror: %s', exc)
        _stop.wait(INTERVAL_S)


def autostart(store) -> None:
    """At service start: run the mirror only if the user turned it on."""
    try:
        if settings(store)['enabled']:
            ensure_running(store)
    except Exception as exc:  # noqa: BLE001
        log.warning('markdown mirror: not started: %s', exc)

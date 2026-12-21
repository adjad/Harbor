"""Mirror memory to a Markdown folder ("Mirror memory to Markdown folder", off by default).

One-way export writes People.md, Projects.md, Preferences.md, Commitments.md and
Index.md into a folder the user chose (default ~/Documents/Harbor Memory). Each
memory is one list line ending in a stable ``<!-- harbor:id=N -->`` comment. Every
file is written to a fresh temporary file in the same folder and moved into place
with os.replace, so a reader never sees half a file. Lines a person adds without a
harbor id are not kept (the header says so): memories are added in Harbor.

Optional two-way sync reads the files back before each export:
  * a line whose text changed is the user's correction: FactStore.edit, which pins it;
  * a line that was removed (from every file: moving a line between files is not a
    removal) is a Forget: FactStore.delete, which secure-deletes the words from the
    search index and records the suppression.
Only a file this store wrote, at its latest export, is read back: each header carries
a random token for this store and a random nonce for that one write (never reused, so
no copy from an earlier write, before an off-and-on included, can pass for the latest). A file from another
Harbor (two Macs syncing one folder), an older copy (a restore, or an editor saving a
buffer it opened before Harbor's last write), or a file without its header changes
nothing and is written again. A removal waits: the line stays out of the files and is
forgotten only if it is still in no file REMOVAL_WAIT_S later, so a line cut from one
file and pasted into another (with an autosaving editor between) is kept. Removals are
held, not applied, when a file that held several memories lost all of them, when one
pass would forget more than a quarter of everything mirrored (more than three
memories), or past MAX_FORGETS_PER_WINDOW in a rolling window.

Facts learned from mail are never mirrored: they stay inside Harbor's store (and its
vault), never in a plain folder that a cloud drive may sync.

Every file is opened relative to the folder's own descriptor with O_NOFOLLOW, and the
folder itself is opened with O_NOFOLLOW, so a link planted in the folder (or in place
of it) can't make the mirror read or write any other file. Files must be regular,
owned by the user and singly linked. Passes from different processes are serialised
with a lock on the folder. The mirror keeps no copy of any memory's text: what it
remembers of the last export is keyed hashes (HMAC with a key of this store's).
"""
from __future__ import annotations

import errno
import fcntl
import hashlib
import hmac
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
STATE = 'markdown_mirror_state'        # {"files": {name: {"hash", "gen"}}, "facts": {id: [name, digest]},
                                       #  "pending": {id: [name, digest, since]}, "forgets": [times]}
STATUS = 'markdown_mirror_status'      # {"last_sync", "error", "forgot", "edited", "held", "skipped"}
STORE = 'markdown_mirror_store'        # {"token", "key"}: this store's identity in its files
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
MAX_FORGET_SHARE = 0.25
MAX_FORGET_FREE = 3
REMOVAL_WAIT_S = 60.0
MAX_FORGETS_PER_WINDOW = 10
FORGET_WINDOW_S = 600.0
VAULT_WARNING = ('HarborVault is on, but this mirror writes your memories as plain text outside the '
                 'encrypted vault. Anyone or anything that can read this folder can read them.')
CLOUD_DRIVE_NOTE = ('If iCloud Drive syncs Desktop and Documents, these files are uploaded to iCloud. '
                    'Facts learned from mail are never mirrored. Lines you add without a harbor id are not kept. '
                    'With two-way sync on, anyone who can change these files can change what Harbor remembers.')
OFF = 'The Markdown mirror is off'

_HEADER = re.compile(rb'<!-- Harbor memory mirror\. store=([0-9a-f]{32}) gen=([0-9a-f]{16})\.')
_LINE = re.compile(r'^\s*[-*+]\s+(?P<text>.*?)\s*<!--\s*harbor:id=(?P<id>\d{1,12})\s*-->\s*$')
_lock = threading.RLock()
_thread: threading.Thread | None = None
_stop = threading.Event()


class MirrorRefused(Exception):
    """The folder or a file in it isn't one the mirror may touch (a link, someone else's)."""


def default_folder() -> Path:
    return Path.home() / 'Documents' / 'Harbor Memory'


# ---------- settings ----------

def settings(store) -> dict:
    raw = store.setting(SETTING, {}) or {}
    folder = raw.get('folder') or str(default_folder())
    return {'enabled': bool(raw.get('enabled')), 'folder': folder, 'two_way': bool(raw.get('two_way')),
            'acknowledged_plaintext': bool(raw.get('acknowledged_plaintext'))}


def status(store) -> dict:
    s = settings(store)
    vault = O.vault_on()
    return {**s, 'title': TITLE, 'default_folder': str(default_folder()), 'vault': vault,
            'warning': VAULT_WARNING if vault else '', 'note': CLOUD_DRIVE_NOTE,
            'files': list(NAMES), **(store.setting(STATUS, {}) or {})}


def _identity(store) -> tuple[str, bytes]:
    ident = store.setting(STORE) or {}
    if not (isinstance(ident.get('token'), str) and re.fullmatch(r'[0-9a-f]{32}', ident['token'])
            and isinstance(ident.get('key'), str) and len(ident['key']) == 64):
        ident = {'token': secrets.token_hex(16), 'key': secrets.token_hex(32)}
        store.set_setting(STORE, ident)
    return ident['token'], bytes.fromhex(ident['key'])


def _harbor_dirs() -> list[Path]:
    from service.config import MOE_DIR
    return [Path(MOE_DIR)]


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _touches_harbor(path: Path) -> bool:
    """`path` is Harbor's data folder, inside it or holds it, by file identity (so
    "~/.MOE" on a case-insensitive disk is caught too)."""
    for harbor in _harbor_dirs():
        if any(_same(p, harbor) for p in (path, *path.parents)):
            return True
        if any(_same(p, path) for p in (harbor, *harbor.parents)):
            return True
        if str(path).casefold().startswith(str(harbor).casefold()):
            return True
    return False


def configure(store, *, enabled=None, folder=None, two_way=None, acknowledge_plaintext=False,
              remove_files=False) -> dict:
    """Change the setting. Turning it on while HarborVault is on needs
    `acknowledge_plaintext` (the app shows VAULT_WARNING first). A folder is stored
    resolved; Harbor's own data folder (or anything in it) is refused. Turning it off
    with `remove_files` deletes the files the mirror wrote there."""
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
            if _touches_harbor(path):
                raise ValueError("Choose a folder outside Harbor's own data")
            if str(path) != current['folder']:
                store.set_setting(STATE, {})          # a new folder starts with no export
            current['folder'] = str(path)
        if two_way is not None:
            current['two_way'] = bool(two_way)
        removed = []
        if enabled is not None:
            if enabled and O.vault_on() and not (acknowledge_plaintext or current['acknowledged_plaintext']):
                raise PermissionError(VAULT_WARNING)
            current['acknowledged_plaintext'] = bool(enabled and (acknowledge_plaintext or current['acknowledged_plaintext']))
            if not enabled and current['enabled'] and remove_files:
                removed = _remove_files(store, current['folder'])
            current['enabled'] = bool(enabled)
            if not enabled:
                store.set_setting(STATE, {})
        store.set_setting(SETTING, current)
    if current['enabled']:
        ensure_running(store)
    out = status(store)
    if removed:
        out['removed'] = removed
    return out


# ---------- the folder, safely ----------

def _open_folder(folder: str, *, create: bool) -> int:
    path = Path(folder)
    if _touches_harbor(path):
        raise MirrorRefused("The mirror folder is inside Harbor's own data; nothing was read or written")
    if create and not os.path.lexists(path):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0))
    except FileNotFoundError:
        raise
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
        if exc.errno in (errno.EISDIR, errno.ENXIO):
            raise MirrorRefused(f'{name} is not a plain file; it was not read') from exc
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


def _remove_files(store, folder: str) -> list[str]:
    """Delete the files this store wrote (its token in the header), never a link or
    anyone else's file. Returns the names removed."""
    token, _ = _identity(store)
    removed = []
    try:
        dfd = _open_folder(folder, create=False)
    except (MirrorRefused, OSError):
        return removed
    try:
        with _FolderLock(dfd):
            _sweep_temp(dfd, token)
            for name in NAMES:
                # Move the entry aside first, then check what was moved: a file swapped in
                # between a check and the delete is put back, never deleted.
                aside = f'.{name}.harbor-{secrets.token_hex(6)}.gone'
                try:
                    os.rename(name, aside, src_dir_fd=dfd, dst_dir_fd=dfd)
                except OSError:
                    continue
                try:
                    data = _read(dfd, aside)
                    header = _header(data or b'')
                    ours = data is not None and bool(header) and header[0] == token
                except (MirrorRefused, OSError):
                    ours = False
                if ours:
                    try:
                        os.unlink(aside, dir_fd=dfd)
                        removed.append(name)
                    except OSError:
                        pass                               # left aside; the next sweep tries again
                else:
                    _put_back(dfd, aside, name)
    except MirrorRefused:
        pass
    finally:
        os.close(dfd)
    return removed


def _put_back(dfd: int, aside: str, name: str) -> None:
    """Return a moved-aside entry that isn't ours, never over something now at its name."""
    try:
        os.stat(name, dir_fd=dfd, follow_symlinks=False)
        return                                         # something is there again: leave ours aside
    except FileNotFoundError:
        pass
    except OSError:
        return
    try:
        os.rename(aside, name, src_dir_fd=dfd, dst_dir_fd=dfd)
    except OSError:
        pass


def _sweep_temp(dfd: int, token: str) -> None:
    """Temporary files a crash left between create and replace hold memories too. Only a
    regular file carrying this store's token is deleted; anything else moved aside is put
    back where it was, or left alone."""
    try:
        names = os.listdir(dfd)
    except OSError:
        return
    for entry in names:
        if not (entry.startswith('.') and '.harbor-' in entry and entry.endswith(('.tmp', '.gone'))):
            continue
        name = entry.split('.harbor-')[0][1:]
        if name not in NAMES:
            continue
        try:
            data = _read(dfd, entry)
            header = _header(data or b'')
            ours = data is not None and bool(header) and header[0] == token
        except (MirrorRefused, OSError):
            ours = False
        if ours:
            try:
                os.unlink(entry, dir_fd=dfd)
            except OSError:
                pass
        elif entry.endswith('.gone'):
            _put_back(dfd, entry, name)


# ---------- format ----------

def _escape(text: str) -> str:
    # One line per memory, and no text can carry a harbor:id comment of its own.
    return ' '.join(text.split()).replace('<!--', '&lt;!--').replace('-->', '--&gt;')


def _unescape(text: str) -> str:
    return text.replace('&lt;!--', '<!--').replace('--&gt;', '-->').strip()


def _as_written(text: str) -> str:
    """A memory's text as it reads back from its line: compared with what a file
    holds, so an untouched line never counts as an edit."""
    return _unescape(_escape(text))


def _digest(key: bytes, text: str) -> str:
    return hmac.new(key, _as_written(text).encode(), hashlib.sha256).hexdigest()


def _file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _header_line(token: str, gen: str) -> str:
    return (f'<!-- Harbor memory mirror. store={token} gen={gen}. Edit a line to correct a memory; '
            'delete a line to forget it (when two-way sync is on). Keep the harbor:id comment at the end '
            'of each line. Lines you add here are not kept: add memories in Harbor. -->')


def _header(data: bytes) -> tuple[str, str] | None:
    m = _HEADER.search(data[:4096])
    return (m.group(1).decode(), m.group(2).decode()) if m else None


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


def render(by_file: dict[str, list[dict]], token: str, gens: dict[str, str]) -> dict[str, bytes]:
    files = {}
    for _, name, title in FILES:
        lines = [f'# {title}', '', _header_line(token, gens[name]), ''] + [_line(f) for f in by_file[name]]
        files[name] = ('\n'.join(lines) + '\n').encode()
    index = ['# Harbor Memory', '', _header_line(token, gens[INDEX]), '',
             'What Harbor knows about you, mirrored from the Memory window on this Mac.', '']
    index += [f'- [{title}]({name}) · {len(by_file[name])}' for _, name, title in FILES]
    if by_file[INDEX]:
        index += ['', '## Other', ''] + [_line(f) for f in by_file[INDEX]]
    files[INDEX] = ('\n'.join(index) + '\n').encode()
    return files


# ---------- sync ----------

def _import(store, dfd: int, state: dict, token: str, key: bytes, result: dict) -> None:
    """Apply the user's edits and removals since the last export, read only from files
    this store wrote at its latest export (token and generation in the header). Only
    facts this mirror exported, and only while Harbor's copy is unchanged since then
    (otherwise Harbor's newer text wins and is written again)."""
    files_state = state.get('files') or {}
    exported = {int(fid): (name, digest) for fid, (name, digest) in (state.get('facts') or {}).items()}
    seen: dict[int, str] = {}           # every harbor line in any readable file
    current: set[str] = set()           # files read back: this store's, latest export, changed
    lines_by_file: dict[str, dict[int, str]] = {}
    for name in NAMES:
        try:
            data = _read(dfd, name)
        except MirrorRefused as exc:
            result['skipped'].append(str(exc))     # replaced with Harbor's own file below
            continue
        if data is None:
            continue
        lines = parse(data)
        for fid, text in lines.items():
            seen.setdefault(fid, text)
        info = files_state.get(name) or {}
        if _file_hash(data) == info.get('hash'):
            continue                                   # untouched
        header = _header(data)
        if not header or header[0] != token:
            result['skipped'].append(f'{name} was not written by this Harbor; it changed nothing')
            continue
        if header[1] != info.get('gen'):
            result['skipped'].append(f'{name} was saved from an older copy; it changed nothing')
            continue
        current.add(name)
        lines_by_file[name] = lines
    if not current:
        return
    # Edits: a line in a current file whose text differs from what was exported.
    for name in current:
        for fid, text in lines_by_file[name].items():
            if fid not in exported or not text or _digest(key, text) == exported[fid][1]:
                continue
            row = store.get(fid)
            if not row or row['status'] != 'active' or _digest(key, row['text']) != exported[fid][1]:
                continue                               # gone, or Harbor changed it since: Harbor wins
            try:
                if store.edit(fid, text):
                    result['edited'] += 1
            except ValueError as exc:
                result['skipped'].append(f'{name}: {exc}')
    # Removals: exported to a current file, and now in no file at all (or its text erased).
    # They wait (state['pending']) before anything is forgotten: see _settle_pending.
    removed = [fid for fid, (name, _) in exported.items()
               if name in current and not seen.get(fid)]
    by_file: dict[str, int] = {}
    for fid in removed:
        by_file[exported[fid][0]] = by_file.get(exported[fid][0], 0) + 1
    held = {name for name, n in by_file.items()
            if n >= 2 and not lines_by_file[name]}     # a file that held several memories, emptied
    if len(removed) > MAX_FORGET_FREE and len(removed) > MAX_FORGET_SHARE * max(1, len(exported)):
        held |= set(by_file)                           # too much at once: forget nothing
    result['held'] += sorted(held)
    now = time.time()
    pending = state.setdefault('pending', {})
    for fid in removed:
        if exported[fid][0] not in held:
            pending.setdefault(str(fid), [exported[fid][0], exported[fid][1], now])


def _settle_pending(store, state: dict, seen: dict[int, str], key: bytes, result: dict) -> None:
    """Forget the removals that have waited REMOVAL_WAIT_S and are still in no file;
    a line that came back (pasted elsewhere) cancels its removal."""
    pending = state.get('pending') or {}
    if not pending:
        return
    now = time.time()
    forgets = [min(t, now) for t in state.get('forgets') or [] if now - min(t, now) < FORGET_WINDOW_S]
    for sid, (name, digest, since) in list(pending.items()):
        if since > now:                                # the clock went back: restart the wait from now
            since = pending[sid][2] = now
        fid = int(sid)
        if seen.get(fid):
            del pending[sid]                           # it came back
            continue
        row = store.get(fid)
        if not row or row['status'] != 'active' or _digest(key, row['text']) != digest:
            del pending[sid]                           # gone, or Harbor changed it since
            continue
        if now - since < REMOVAL_WAIT_S:
            result['waiting'] += 1
            continue
        if len(forgets) >= MAX_FORGETS_PER_WINDOW:
            if name not in result['held']:
                result['held'].append(name)
            continue
        del pending[sid]
        if store.delete(fid):
            result['forgot'] += 1
            forgets.append(now)
    state['forgets'] = forgets


def _seen_everywhere(dfd: int) -> dict[int, str]:
    seen: dict[int, str] = {}
    for name in NAMES:
        try:
            data = _read(dfd, name)
        except MirrorRefused:
            continue
        for fid, text in parse(data or b'').items():
            seen.setdefault(fid, text)
    return seen


def _drop_forgotten(store, dfd: int, token: str, result: dict) -> None:
    """While plain text is paused (the vault was turned on), still take forgotten
    memories out of this store's files: only lines are removed, nothing is added."""
    for name in NAMES:
        try:
            data = _read(dfd, name)
        except MirrorRefused:
            continue
        header = _header(data or b'')
        if data is None or not header or header[0] != token:
            continue
        kept, changed = [], False
        for raw in data.decode('utf-8', errors='replace').splitlines():
            m = _LINE.match(raw)
            if m:
                row = store.get(int(m.group('id')))
                if not row or row['status'] != 'active':
                    changed = True
                    continue
            kept.append(raw)
        if changed:
            _write(dfd, name, ('\n'.join(kept) + '\n').encode())
            result['written'].append(name)


class _FolderLock:
    """One pass at a time across processes: an flock on the folder's descriptor."""

    def __init__(self, dfd):
        self.dfd = dfd

    def __enter__(self):
        try:
            fcntl.flock(self.dfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise MirrorRefused('Another Harbor process is syncing this folder; try again shortly') from exc
        except OSError as exc:
            if exc.errno in (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK):
                self.dfd = None                          # a volume without locks: go on unlocked
                return self
            raise
        return self

    def __exit__(self, *exc):
        if self.dfd is not None:
            fcntl.flock(self.dfd, fcntl.LOCK_UN)


def sync(store, *, force: bool = False) -> dict:
    """One pass: read the files back (two-way only), then write them again where they
    differ. Does nothing while the setting is off unless `force`. Never raises for a
    refused file or folder: the error is returned and kept for the setting row."""
    result = {'ok': True, 'forgot': 0, 'edited': 0, 'waiting': 0, 'held': [], 'skipped': [], 'written': [],
              'error': ''}
    with _lock:
        s = settings(store)
        if not s['enabled'] and not force:
            return {**result, 'ok': False, 'error': OFF}
        paused = s['enabled'] and not s['acknowledged_plaintext'] and O.vault_on()
        try:
            dfd = _open_folder(s['folder'], create=not paused)
        except FileNotFoundError:
            return _finish(store, {**result, 'ok': not paused, 'error': '' if not paused else _paused()})
        except (MirrorRefused, OSError) as exc:
            return _finish(store, {**result, 'ok': False, 'error': str(exc)})
        try:
            with _FolderLock(dfd):
                token, key = _identity(store)
                if paused:
                    # HarborVault was turned on after the mirror: no new plain text until
                    # the user says yes again; forgotten memories still leave the files.
                    _drop_forgotten(store, dfd, token, result)
                    result.update(ok=False, error=_paused())
                else:
                    _sweep_temp(dfd, token)
                    state = store.setting(STATE, {}) or {}
                    if s['two_way'] and state:
                        _import(store, dfd, state, token, key, result)
                        _settle_pending(store, state, _seen_everywhere(dfd), key, result)
                    else:
                        state.pop('pending', None)
                    _export(store, dfd, state, token, key, result)
        except (MirrorRefused, OSError) as exc:
            result.update(ok=False, error=str(exc))
        finally:
            os.close(dfd)
        return _finish(store, result)


def _paused() -> str:
    return VAULT_WARNING + ' Turn the mirror off and on again to confirm.'


def _export(store, dfd: int, state: dict, token: str, key: bytes, result: dict) -> None:
    """Write each file whose content differs. A file whose memories changed moves to a
    new generation, so a copy saved from before this write can never change anything."""
    pending = state.get('pending') or {}
    by_file = {name: [f for f in rows if str(f['id']) not in pending]      # waiting removals stay out
               for name, rows in _mirrored(store).items()}
    old = state.get('files') or {}
    gens = {name: str((old.get(name) or {}).get('gen') or '') for name in NAMES}
    gens = {name: g if re.fullmatch(r'[0-9a-f]{16}', g) else secrets.token_hex(8) for name, g in gens.items()}
    same_gen = render(by_file, token, gens)
    new_state = {'files': {}, 'facts': {}, 'pending': pending, 'forgets': state.get('forgets') or []}
    for name in NAMES:
        data = same_gen[name]
        if (old.get(name) or {}).get('hash') != _file_hash(data):
            gens[name] = secrets.token_hex(8)          # a new write: a nonce never used before
            data = render(by_file, token, gens)[name]
        try:
            on_disk = _read(dfd, name)
        except MirrorRefused:
            on_disk = None
        if on_disk != data:
            try:
                _write(dfd, name, data)
                result['written'].append(name)
            except OSError as exc:           # a folder planted at the name, say
                result['skipped'].append(f'{name} could not be written: {exc.strerror or exc}')
                continue
        new_state['files'][name] = {'hash': _file_hash(data), 'gen': gens[name]}
        for fact in by_file[name]:
            new_state['facts'][str(fact['id'])] = [name, _digest(key, fact['text'])]
    for sid, (name, digest, _) in pending.items():     # still exported, for the next pass's check
        new_state['facts'].setdefault(sid, [name, digest])
    store.set_setting(STATE, new_state)


def _finish(store, result: dict) -> dict:
    try:
        store.set_setting(STATUS, {'last_sync': time.time(), 'error': result['error'],
                                   'forgot': result['forgot'], 'edited': result['edited'],
                                   'held': result['held'], 'waiting': result.get('waiting', 0),
                                   'skipped': result['skipped'][:20]})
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
    global _thread
    while not _stop.is_set():
        try:
            with _lock:
                if not settings(store)['enabled']:
                    # Decided under the lock that ensure_running takes, so a quick
                    # off-and-on can't leave the loop gone with the setting on.
                    _thread = None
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

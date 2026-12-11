"""Finding files on a Linux desktop: the file index if there is one, else Harbor's own look.

Backends are tried in order: LocalSearch (GNOME), Baloo (KDE), plocate (names only), then a
bounded walk of the person's folders and of the home folder. An index that finds nothing for
a name is followed by the walk, because an index does not cover every folder. The answer has
the Mac's shape (service.tools.files_tools) and says what was searched when that was not
everything.
"""
from __future__ import annotations

import os
import re
import stat
import time
from collections import deque
from pathlib import Path
from urllib.parse import unquote_to_bytes

from service.linux import bus
from service.linux.desktop import folders, proc
from service.linux.desktop import session as sessions

_DEFAULT_HITS, _MAX_HITS = 15, 40
_INDEX_HITS = 400            # what an index is asked for; the best few are shown

BUDGET = 2.0                 # seconds the walk may take
MAX_ENTRIES = 40_000         # directory entries the walk looks at
MAX_DEPTH = 8
MAX_FILE = 1024 * 1024       # the largest file whose words are read

_SERVICES = ("org.freedesktop.LocalSearch3", "org.freedesktop.Tracker3.Miner.Files")
_SPARQL_PROGRAMS = ("tinysparql", "tracker3")
_PROBE_FOR = 30.0            # seconds a "no such backend" answer is believed

KINDS = ("pdf", "image", "movie", "audio", "text", "folder", "app", "document")
_EXT = {
    "pdf": {".pdf"},
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg", ".heic",
              ".avif"},
    "movie": {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mpg", ".mpeg", ".ogv"},
    "audio": {".mp3", ".flac", ".ogg", ".opus", ".wav", ".m4a", ".aac", ".oga", ".wma"},
    "text": {".txt", ".md", ".rst", ".log", ".csv", ".json", ".yaml", ".yml", ".xml", ".ini",
             ".toml", ".tex", ".org", ".conf", ".html"},
}
_EXT["document"] = _EXT["pdf"] | {
    ".txt", ".md", ".rst", ".tex", ".org", ".csv", ".doc", ".docx", ".odt", ".rtf", ".epub",
    ".xls", ".xlsx", ".ods", ".ppt", ".pptx", ".odp"}
# The same kinds as MIME type prefixes, for an index that knows them.
_MIME = {
    "pdf": ("application/pdf",), "image": ("image/",), "movie": ("video/",), "audio": ("audio/",),
    "text": ("text/",),
    "document": ("application/pdf", "application/msword", "application/vnd.", "application/rtf",
                 "application/epub", "text/"),
}

# Places that are never what someone means by "my files".
_NOISE = ("/.cache/", "/.config/", "/.local/share/", "/.Trash/", "/.Trash-", "/node_modules/",
          "/.git/", "/.venv/", "/venv/", "/site-packages/", "/__pycache__/", "/snap/",
          "/.var/app/", "/.npm/", "/.cargo/", "/.rustup/")
_SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages", "snap", "Trash"}

_known: dict[str, tuple[float, object]] = {}      # backend -> (when probed, what it needs)


def _now() -> float:
    return time.monotonic()


def _xdg(name: str, default: str) -> Path:
    value = os.environ.get(name, "")
    return Path(value) if value and os.path.isabs(value) else Path.home() / default


def _private_roots() -> list[str]:
    """Where Harbor keeps its own data and where keys live: never listed."""
    home = Path.home()
    from service.safety import policy
    try:
        keys = policy._credential_roots()
    except Exception:  # noqa: BLE001 - the Harbor folders below still stand
        keys = []
    roots = [*keys, home / ".moe", home / ".ssh", home / ".gnupg", home / ".password-store",
             _xdg("XDG_DATA_HOME", ".local/share") / "harbor",
             _xdg("XDG_DATA_HOME", ".local/share") / "keyrings",
             _xdg("XDG_DATA_HOME", ".local/share") / "kwalletd",
             _xdg("XDG_STATE_HOME", ".local/state") / "harbor",
             _xdg("XDG_CONFIG_HOME", ".config") / "harbor"]
    return sorted({str(p) for p in roots} | {os.path.realpath(p) for p in roots})


def _is_private(path: str, roots: list[str]) -> bool:
    for candidate in {path, os.path.realpath(path)}:
        if any(candidate == r or candidate.startswith(r + "/") for r in roots):
            return True
    return False


def _clean(text: str) -> bool:
    return not any(ord(c) < 32 or ord(c) == 127 for c in text)


# -- what a kind of file is -----------------------------------------------------------

def _kind_ok(path: str, kind: str) -> bool:
    if not kind:
        return True
    if kind == "folder":
        return os.path.isdir(path)
    if kind == "app":
        return path.endswith(".desktop")
    return os.path.splitext(path)[1].lower() in _EXT[kind] and not os.path.isdir(path)


# -- LocalSearch ----------------------------------------------------------------------

def _literal(text: str) -> str:
    """`text` as a SPARQL string literal: control characters go, backslash and quote are escaped."""
    kept = "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in text)
    return '"' + kept.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _sparql(words: list[str], kind: str, content: bool, scope: Path | None) -> str:
    """The query, in the shape `tracker3 search` uses: an information element, the file it is
    stored as (whose IRI is the file's URL), fts:match for words in it."""
    if content:
        tokens = [t for w in words for t in re.findall(r"[^\W_]+", w)]
        body = f"?ie nie:isStoredAs ?f ; fts:match {_literal(' '.join(t + '*' for t in tokens))} ."
    else:
        body = "?ie nie:isStoredAs ?f . ?f nfo:fileName ?n ."
    if kind == "folder":
        body += " ?ie a nfo:Folder ."
    filters = [] if content else [f"CONTAINS(LCASE(?n), {_literal(w)})" for w in words]
    if kind in _MIME:
        body += " ?ie nie:mimeType ?m ."
        filters.append("(" + " || ".join(f"STRSTARTS(?m, {_literal(p)})" for p in _MIME[kind]) + ")")
    if scope is not None:
        # GLib leaves more characters unescaped in a file URI than Path.as_uri() does, so the
        # prefix stops at the first character both agree on; _accept checks the real folder.
        uri = scope.as_uri()[len("file://"):]
        filters.append(f"STRSTARTS(STR(?f), {_literal('file://' + re.match(r'[A-Za-z0-9/._-]*', uri)[0])})")
    where = f"FILTER({' && '.join(filters)})" if filters else ""
    return f"SELECT DISTINCT ?f WHERE {{ {body} {where} }} LIMIT {_INDEX_HITS}"


def _running_indexes() -> list[str]:
    """The LocalSearch services on the bus now. Asking one that isn't there would start it:
    an index the person switched off, or a second copy beside one that is just starting."""
    try:
        with bus.connect() as session:
            return [name for name in _SERVICES if session.has(name)]
    except (bus.BusError, OSError):
        return []


def _tracker() -> list[str] | None:
    """The argv start that reaches the running file index, or None. Remembered a while."""
    seen = _known.get("localsearch")
    if seen and (seen[1] or _now() - seen[0] < _PROBE_FOR):
        return seen[1]
    found = None
    programs = [path for path in map(proc.which, _SPARQL_PROGRAMS) if path]
    services = _running_indexes() if programs else []
    for path in programs:
        for service in services:
            argv = [path, "sparql", f"--dbus-service={service}"]
            if proc.run([*argv, "--query=SELECT ?f { ?f a nfo:FileDataObject } LIMIT 1"], timeout=3).ok:
                found = argv
                break
        if found:
            break
    _known["localsearch"] = (_now(), found)
    return found


def _urls(text: str) -> list[str]:
    out = []
    # Only one column is printed, and GLib leaves ' and , unescaped in a file URI.
    for url in re.findall(r"file:///\S*", text):
        path = os.fsdecode(unquote_to_bytes(url[len("file://"):]))
        if path.startswith("/") and _clean(path):
            out.append(path)
    return out


def _localsearch(words, kind, content, scope) -> list[str] | None:
    base = _tracker()
    if not base:
        return None
    found = proc.run([*base, f"--query={_sparql(words, kind, content, scope)}"], timeout=8)
    return _urls(found.out) if found.ok else None


# -- Baloo ----------------------------------------------------------------------------

def _kde() -> bool:
    """Both indexes may be installed; on KDE its own is the one kept up to date."""
    return sessions.detect().desktop == "kde"


def _baloo_programs() -> tuple[str, str] | None:
    seen = _known.get("baloo")
    if seen and (seen[1] or _now() - seen[0] < _PROBE_FOR):
        return seen[1]
    found = None
    for control, search in (("balooctl6", "baloosearch6"), ("balooctl", "baloosearch")):
        if proc.which(control) and proc.which(search):
            status = proc.run([control, "status"], timeout=3)
            text = status.out.lower()
            if status.ok and "running" in text and "not running" not in text and "disabled" not in text:
                found = (control, search)
                break
    _known["baloo"] = (_now(), found)
    return found


def _baloo(words, kind, content, scope) -> list[str] | None:
    programs = _baloo_programs()
    if not programs:
        return None
    tokens = [t for w in words for t in re.findall(r"[^\W_]+", w)]
    if not tokens:
        return []
    found = proc.run([programs[1], "-l", str(_INDEX_HITS * 2), "--", " ".join(tokens)], timeout=8)
    if not found.ok:
        return None
    paths = [re.sub(r"\x1b\[[0-9;]*m", "", ln).strip() for ln in found.out.splitlines()]
    paths = [p for p in paths if p.startswith("/") and _clean(p)]
    if not content:        # Baloo also matches words inside files; a name search wants names
        paths = [p for p in paths if all(w in os.path.basename(p).casefold() for w in words)]
    return paths


# -- plocate --------------------------------------------------------------------------

def _plocate(words, kind, content, scope) -> list[str] | None:
    program = proc.which("plocate")
    if content or not program:
        return None
    found = proc.run([program, "-i", "-b", "--null", "-l", "5000", "--", *words], timeout=8)
    if found.code == 1 and not found.err:
        return []
    if not found.ok:
        return None
    return [p for p in found.out.split("\0") if p.startswith("/") and _clean(p)]


# -- apps -----------------------------------------------------------------------------

def _apps(words: list[str]) -> list[str]:
    """Desktop entries whose name has every word."""
    home = Path.home()
    data = os.environ.get("XDG_DATA_DIRS", "") or "/usr/local/share:/usr/share"
    folders_ = [_xdg("XDG_DATA_HOME", ".local/share"), *map(Path, data.split(":")),
                home / ".local/share/flatpak/exports/share", Path("/var/lib/flatpak/exports/share")]
    hits, seen, count = [], set(), 0
    for base in folders_:
        try:
            names = sorted(os.listdir(base / "applications"))
        except OSError:
            continue
        for file in names:
            path = str(base / "applications" / file)
            if not file.endswith(".desktop") or file in seen:
                continue
            seen.add(file)
            count += 1
            if count > 3000:
                return hits
            try:
                with open(path, "rb") as handle:
                    text = handle.read(16384).decode("utf-8", "replace")
            except OSError:
                continue
            entry = _desktop_entry(text)
            if entry.get("Type") != "Application" or "true" in (entry.get("NoDisplay"), entry.get("Hidden")):
                continue
            label = f"{entry.get('Name', '')} {entry.get('GenericName', '')} {file[:-8]}".casefold()
            if all(w in label for w in words):
                hits.append(path)
    return hits


def _desktop_entry(text: str) -> dict[str, str]:
    out, inside = {}, False
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            inside = line == "[Desktop Entry]"
        elif inside and "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out.setdefault(key.strip(), value.strip())
    return out


# -- Harbor's own look ----------------------------------------------------------------

def _readable_text(path: str, words: list[str]) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
            return False
        data = os.read(fd, MAX_FILE + 1)
    except OSError:
        return False
    finally:
        os.close(fd)
    if b"\0" in data[:4096]:
        return False
    text = data.decode("utf-8", "replace").casefold()
    return all(w in text for w in words)


def _walk(roots: list[Path], words, kind, content, deadline: float, skip: set[str],
          private: list[str]) -> tuple[list[str], str]:
    """(hits, why it stopped early or ""). Breadth first, so the shallow files come first."""
    hits, looked, why, deep = [], 0, "", False
    for root in roots:
        try:
            device = os.stat(root).st_dev
        except OSError:
            continue
        queue = deque([(str(root), 0)])
        while queue and not why:
            here, depth = queue.popleft()
            try:
                scan = os.scandir(here)
            except OSError:
                continue
            with scan:
                for entry in scan:
                    looked += 1
                    if looked > MAX_ENTRIES:
                        why = "size"
                    elif _now() > deadline:
                        why = "time"
                    if why:
                        break
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    lowered = name.casefold()
                    if is_dir:
                        if name in _SKIP_DIRS or entry.path in skip or entry.path in private:
                            continue
                        if not content and kind in ("", "folder") and all(w in lowered for w in words):
                            hits.append(entry.path)
                        try:
                            same = entry.stat(follow_symlinks=False).st_dev == device
                        except OSError:
                            continue
                        if same and depth < MAX_DEPTH:
                            queue.append((entry.path, depth + 1))
                        elif same:
                            deep = True
                    elif kind == "folder":
                        continue
                    elif content:
                        if _kind_ok(entry.path, kind) and entry.is_file(follow_symlinks=False) \
                                and _readable_text(entry.path, words):
                            hits.append(entry.path)
                    elif all(w in lowered for w in words) and _kind_ok(entry.path, kind):
                        hits.append(entry.path)
        if why:
            break
    return hits, why or ("depth" if deep else "")


def _accept(raw: list[str], root: Path | None, kind: str, check_kind: bool) -> list[str]:
    """Paths that still exist, are inside the folder asked about, may be listed, and are the
    kind asked for."""
    private = _private_roots()
    scope = str(root).rstrip("/") + "/" if root else ""
    out, seen = [], set()
    for path in raw:
        if path in seen or not _clean(path) or (scope and not path.startswith(scope)):
            continue
        seen.add(path)
        if os.path.exists(path) and not _is_private(path, private) \
                and (not check_kind or _kind_ok(path, kind)):
            out.append(path)
    return out


def _own(path: str) -> bool:
    """A file of the person's: in their home or on a drive, not hidden, not a program's."""
    home = str(Path.home()) + "/"
    place = next((p for p in (home, "/media/", "/run/media/", "/mnt/") if path.startswith(p)), "")
    return bool(place) and "/." not in path[len(place) - 1:] and not any(n in path for n in _NOISE)


def _shown(path: Path) -> str:
    home, text = str(Path.home()), str(path)
    if text == home:
        return "your home folder"
    return "~" + text[len(home):] if text.startswith(home + "/") else text


def _note(what: str, where: str, why: str) -> str:
    tail = {"time": f"; the search stopped after {BUDGET:g} seconds, so there may be more",
            "size": "; it stopped after looking at very many files, so there may be more",
            "depth": "; it went only so deep, so there may be more"}.get(why, "")
    return f"Searched {what} {where}{tail}."


def _search(words, kind, content, root: Path | None) -> tuple[list[str], str, str]:
    """(paths, who found them, what was searched when that wasn't everything)."""
    if kind == "app":
        return _apps(words), "Harbor", "Searched the apps installed on this computer."
    indexes = (("LocalSearch", _localsearch, True, ""),
               ("Baloo", _baloo, False, ""),
               ("the file index", _plocate, False,
                "Searched file names only, from the system's file list, which may be a day old."))
    if _kde():
        indexes = (indexes[1], indexes[0], indexes[2])
    last = None                  # the system's own files: only when the person has none that fit
    for label, backend, native_kind, note in indexes:
        raw = backend(words, kind, content, root)
        if raw is None:
            continue
        hits = _accept(raw, root, kind, check_kind=not (native_kind and kind in _MIME))
        if backend is _plocate and root is None:
            own = [path for path in hits if _own(path)]
            if hits and not own:
                last = hits, label, note
            hits = own
        if hits:                 # an index that finds nothing may not have seen a new file yet
            return hits, label, note
    deadline = _now() + BUDGET
    private = _private_roots()
    what = "file contents" if content else "file names"
    if root is not None:
        hits, why = _walk([root], words, kind, content, deadline, set(), private)
        return _accept(hits, root, kind, False), "Harbor", _note(what, f"in {_shown(root)}", why)
    mine = sorted({str(p) for p in folders.user_folders().values() if p.is_dir()})
    hits, why = _walk([Path(p) for p in mine], words, kind, content, deadline, set(), private)
    hits = _accept(hits, None, kind, False)
    where = "in your own folders"
    if not hits and why not in ("time", "size"):
        hits, why = _walk([Path.home()], words, kind, content, deadline, set(mine), private)
        hits = _accept(hits, None, kind, False)
        where = "in your home folder"
    if not hits and last:
        return last
    return hits, "Harbor", _note(what, where, why)


def find_files(query: str, folder: str = "", kind: str = "", content: bool = False,
               limit: int = _DEFAULT_HITS) -> str:
    query = (query or "").strip()
    if not query:
        return "(error: find_files needs a `query` — what should I look for?)"
    # Here, not above: loading the tools opens Harbor's databases, which `harbor doctor` must not.
    from service.tools.files_tools import _fmt, _wrong_account_path, _words, rank_hits
    if folder and (msg := _wrong_account_path(folder)):
        return msg
    kind = (kind or "").strip().lower()
    if kind and kind not in KINDS:
        return f"(error: unknown kind {kind!r}. Use one of: {', '.join(sorted(KINDS))}.)"
    root = None
    if folder:
        folder = folders.localized(folder)
        root = Path(os.path.abspath(os.path.expanduser(folder)))
        if not root.is_dir():
            anc = root.parent
            while anc != anc.parent and not anc.is_dir():
                anc = anc.parent
            try:
                os.listdir(anc)
            except PermissionError:
                return f"(error: Harbor isn't allowed to look inside {_shown(anc)}.)"
            except OSError:
                pass
            return f"(error: {folder} is not a folder on this computer)"
    words = [w.casefold() for w in _words(query)] or [query.casefold()]
    paths, source, note = _search(words, kind, content, root)

    clean = [p for p in paths if not any(seg in p for seg in _NOISE)]
    shown = clean or paths          # when only noise matched, the noise was the answer
    if not shown:
        where = f" under {folder}" if folder else ""
        scope = "contents" if content else "names"
        tip = "" if content else " Try content=true to search inside documents."
        return " ".join(part for part in (f"No files{where} matched {query!r} by {scope}.{tip}".strip(),
                                          note) if part)
    try:
        top = max(1, min(int(limit or _DEFAULT_HITS), _MAX_HITS))
    except (TypeError, ValueError):
        top = _DEFAULT_HITS
    places = tuple(os.path.relpath(p, Path.home()) for p in folders.user_folders().values()
                   if p.is_relative_to(Path.home()))
    ranked = rank_hits(shown, query, places)
    out = _fmt(ranked[:top], total=len(shown), source=source)
    return out + (f"\n\n{note}" if note else "")


_BALOO_SAYS = "Harbor searches file names and contents with the desktop's file index (Baloo)."


def search_backend() -> tuple[str, str]:
    """(short name, a sentence) for what find_files would use now."""
    if _kde() and _baloo_programs():
        return "baloo", _BALOO_SAYS
    if _tracker():
        return "localsearch", "Harbor searches file names and contents with the desktop's file index (LocalSearch)."
    if _baloo_programs():
        return "baloo", _BALOO_SAYS
    if proc.which("plocate"):
        return "plocate", "Harbor searches file names with the system's file list (plocate), then looks through your folders itself."
    return "walk", f"No file index is running, so Harbor looks through your folders itself, for up to {BUDGET:g} seconds."

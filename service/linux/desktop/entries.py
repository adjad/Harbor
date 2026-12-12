"""The apps installed on this computer, read from Desktop Entry files.

Harbor reads the files itself, bounded and strict, so that deciding what an app is never
depends on a program being installed and a safety check can ask quickly. The index is
rebuilt only when a folder it read changes.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass

MAX_FILE_BYTES = 64 * 1024
MAX_FILES = 5000
MAX_DEPTH = 6

_KEY = re.compile(r"^[A-Za-z0-9-]+(\[[A-Za-z0-9_.@-]+\])?$")


@dataclass(frozen=True)
class Entry:
    id: str                               # the desktop-file id without ".desktop"
    path: str
    name: str                             # as the person's language spells it
    names: tuple[str, ...] = ()           # that, then the plain Name
    generic: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    wm_class: str = ""
    dbus_activatable: bool = False
    mimes: tuple[str, ...] = ()
    exec: str = ""
    workdir: str = ""
    terminal: bool = False
    icon: str = ""
    no_display: bool = False

    @property
    def takes_target(self) -> bool:
        """The app can be handed a file or a link."""
        return self.dbus_activatable or bool(re.search(r"%[fFuU]", self.exec))


@dataclass(frozen=True)
class Index:
    entries: tuple[Entry, ...]
    by_key: dict[str, Entry]

    def shown(self) -> list[Entry]:
        return [e for e in self.entries if not e.no_display]


# -- parsing --------------------------------------------------------------------------

def _unescape(raw: str, as_list: bool = False):
    """The Desktop Entry string escapes; as a list, split on the `;` that is not escaped."""
    items, now, at = [], [], 0
    table = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    while at < len(raw):
        c = raw[at]
        if c == "\\" and at + 1 < len(raw):
            nxt = raw[at + 1]
            if nxt in table or (as_list and nxt == ";"):
                now.append(table.get(nxt, nxt))
                at += 2
                continue
        if as_list and c == ";":
            items.append("".join(now))
            now = []
        else:
            now.append(c)
        at += 1
    if not as_list:
        return "".join(now)
    if now:
        items.append("".join(now))
    return [i for i in items if i]


def parse(text: str) -> dict[str, str] | None:
    """The raw `[Desktop Entry]` keys (`Name[de]` kept whole), or None for a file that breaks
    the format: a stray line, a repeated key or group, a NUL."""
    if "\0" in text:
        return None
    found: dict[str, str] = {}
    state = "before"
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            if not line.endswith("]"):
                return None
            if line == "[Desktop Entry]":
                if state != "before":
                    return None
                state = "in"
            elif state == "in":
                state = "after"
                break
            continue
        if state == "before":
            return None
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not _KEY.match(key) or key in found:
            return None
        found[key] = value.strip()
    return found if state != "before" else None


def _locale_keys(environ) -> list[str]:
    """`de_AT.UTF-8@euro` becomes de_AT@euro, de_AT, de@euro, de: the order a localized key is
    tried in."""
    langs = [x for x in environ.get("LANGUAGE", "").split(":") if x]
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if environ.get(var):
            langs.append(environ[var])
            break
    out: list[str] = []
    for lang in langs:
        if lang in ("C", "POSIX") or lang.startswith(("C.", "POSIX.")):
            continue
        lang, _, modifier = lang.partition("@")
        lang = lang.partition(".")[0]
        base, _, country = lang.partition("_")
        for key in ((f"{base}_{country}@{modifier}" if country and modifier else ""),
                    (f"{base}_{country}" if country else ""),
                    (f"{base}@{modifier}" if modifier else ""), base):
            if key and key not in out:
                out.append(key)
    return out


def _localized(raw: dict[str, str], key: str, locales: list[str], as_list: bool):
    """The best localized value of `key`, then the plain one: both are lists, or both strings."""
    out = []
    for loc in locales:
        if f"{key}[{loc}]" in raw:
            out.append(_unescape(raw[f"{key}[{loc}]"], as_list))
            break
    if key in raw:
        out.append(_unescape(raw[key], as_list))
    return out


def _program_found(program: str, path_env: str) -> bool:
    if "/" in program:
        return os.path.isfile(program) and os.access(program, os.X_OK)
    return any(os.path.isfile(os.path.join(d, program)) and os.access(os.path.join(d, program), os.X_OK)
               for d in path_env.split(":") if d)


def _entry(file_id: str, path: str, text: str, environ, locales) -> Entry | None:
    """An Entry, or None when the file is not an app to offer. A Hidden or wrong-desktop file
    still takes its id (the caller records it first): it stands for "removed here"."""
    raw = parse(text)
    if raw is None or raw.get("Type") != "Application" or raw.get("Hidden") == "true":
        return None
    names = [n for n in _localized(raw, "Name", locales, False) if n]
    if not names:
        return None
    desktops = {d.casefold() for d in environ.get("XDG_CURRENT_DESKTOP", "").split(":") if d}
    only = {d.casefold() for d in _unescape(raw.get("OnlyShowIn", ""), True)}
    never = {d.casefold() for d in _unescape(raw.get("NotShowIn", ""), True)}
    if (raw.get("OnlyShowIn") and not desktops & only) or desktops & never:
        return None
    command = _unescape(raw.get("Exec", ""))
    dbus = raw.get("DBusActivatable") == "true"
    if not command and not dbus:
        return None
    try_exec = _unescape(raw.get("TryExec", ""))
    if try_exec and not _program_found(try_exec, environ.get("PATH", "")):
        return None

    def many(key):
        merged: list[str] = []
        for part in _localized(raw, key, locales, True):
            merged += [x for x in part if x not in merged]
        return tuple(merged)

    workdir = _unescape(raw.get("Path", ""))
    return Entry(
        id=file_id, path=path, name=names[0], names=tuple(dict.fromkeys(names)),
        generic=many("GenericName"), keywords=many("Keywords"),
        categories=tuple(_unescape(raw.get("Categories", ""), True)),
        wm_class=_unescape(raw.get("StartupWMClass", "")), dbus_activatable=dbus,
        mimes=tuple(_unescape(raw.get("MimeType", ""), True)), exec=command,
        workdir=workdir if os.path.isabs(workdir) else "",
        terminal=raw.get("Terminal") == "true", icon=_unescape(raw.get("Icon", "")),
        no_display=raw.get("NoDisplay") == "true")


# -- the folders ----------------------------------------------------------------------

def folders(environ=None) -> list[str]:
    """Where entries live, the person's own first: an earlier folder wins by id."""
    env = os.environ if environ is None else environ
    home = os.path.expanduser("~")
    data_home = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    roots = [data_home, *data_dirs]
    found = [os.path.join(r, "applications") for r in roots if r and os.path.isabs(r)]
    found += [os.path.join(home, ".local/share/flatpak/exports/share/applications"),
              "/var/lib/flatpak/exports/share/applications",
              "/var/lib/snapd/desktop/applications"]
    return list(dict.fromkeys(found))


def _desktop_files(top: str, budget: list[int], seen_dirs: list[str]):
    """(id, path) for each .desktop file under `top`, subfolders joined into the id with "-".
    A linked folder inside is not followed; the flatpak exports link files, which is fine."""
    stack = [(top, "", 0)]
    while stack:
        folder, prefix, depth = stack.pop()
        seen_dirs.append(folder)
        try:
            with os.scandir(folder) as it:
                found = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for item in found:
            try:
                if item.is_dir(follow_symlinks=False):
                    if depth < MAX_DEPTH:
                        stack.append((item.path, f"{prefix}{item.name}-", depth + 1))
                elif item.name.endswith(".desktop") and item.is_file():
                    if budget[0] <= 0:
                        return
                    budget[0] -= 1
                    yield prefix + item.name[:-len(".desktop")], item.path
            except OSError:
                continue


def _read(path: str) -> str | None:
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_FILE_BYTES + 1)
        return data.decode("utf-8") if len(data) <= MAX_FILE_BYTES else None
    except (OSError, UnicodeDecodeError):
        return None


def _key_map(entries: tuple[Entry, ...]) -> dict[str, Entry]:
    """Everything a window or a process might call an app, folded: best claims first."""
    out: dict[str, Entry] = {}
    passes = (lambda e: [e.id], lambda e: [e.wm_class], lambda e: [_program(e.exec)],
              lambda e: [e.id.rsplit(".", 1)[-1]], lambda e: list(e.names))
    for pick in passes:
        for e in entries:
            for key in pick(e):
                if key:
                    out.setdefault(key.casefold(), e)
    return out


def _program(command: str) -> str:
    """The program an Exec line runs, by name: "" when it only wraps another (env, flatpak,
    sh), since that name would match every other app run the same way."""
    words = command.split()
    while words and (words[0] == "env" or "=" in words[0]):
        words.pop(0)
    name = os.path.basename(words[0].strip("\"'")) if words else ""
    # python3.12, electron34 and java21 are the same wrapper as python, electron and java.
    return "" if re.sub(r"[\d.]+$", "", name) in WRAPPERS else name


WRAPPERS = frozenset({
    "env", "sh", "bash", "dash", "zsh", "fish", "python", "perl", "ruby", "node", "java", "electron",
    "gjs", "mono", "deno", "bun", "dotnet", "php", "lua", "wish",
    "flatpak", "snap", "gtk-launch", "gio", "systemd-run", "xdg-open", "dbus-launch", "sudo",
    "pkexec", "nohup", "setsid", "nice", "sandbox", "bwrap", "firejail", "xterm", "wine",
})


def _build(environ) -> tuple[Index, list[str]]:
    locales = _locale_keys(environ)
    budget = [MAX_FILES]
    taken: set[str] = set()
    out: list[Entry] = []
    dirs: list[str] = []
    for top in folders(environ):
        dirs.append(top)
        for file_id, path in _desktop_files(top, budget, dirs):
            if file_id in taken:
                continue
            taken.add(file_id)
            text = _read(path)
            made = _entry(file_id, path, text, environ, locales) if text is not None else None
            if made is not None:
                out.append(made)
    entries = tuple(out)
    return Index(entries, _key_map(entries)), list(dict.fromkeys(dirs))


# -- the cache ------------------------------------------------------------------------

_lock = threading.Lock()
_cached: tuple | None = None        # (stamp, Index, folders read)


def _stamp(dirs: list[str], environ) -> tuple:
    marks = []
    for d in dirs:
        try:
            marks.append((d, os.stat(d).st_mtime_ns))
        except OSError:
            marks.append((d, None))
    wanted = ("XDG_DATA_HOME", "XDG_DATA_DIRS", "XDG_CURRENT_DESKTOP", "LANGUAGE", "LC_ALL",
              "LC_MESSAGES", "LANG", "PATH", "HOME")
    return tuple(marks), tuple(environ.get(k, "") for k in wanted)


def index() -> Index:
    """The installed apps. Quick when nothing changed: a stat for each folder read."""
    global _cached
    environ = os.environ
    with _lock:
        if _cached is not None:
            stamp, found, dirs = _cached
            if _stamp(dirs, environ) == stamp:
                return found
        found, dirs = _build(environ)
        _cached = (_stamp(dirs, environ), found, dirs)
        return found


def shown() -> list[Entry]:
    """The apps a person would see in a menu."""
    return index().shown()


def forms(app_id: str) -> list[str]:
    """An app id as given, then without a ".desktop" ending. Both count: a file is named
    firefox.desktop, but Bitwarden's own id is com.bitwarden.desktop."""
    given = " ".join(app_id.split()).casefold()
    return [given, given[:-len(".desktop")]] if given.endswith(".desktop") and given != ".desktop" else [given]


def by_id(file_id: str) -> Entry | None:
    wanted = forms(file_id)
    return next((e for e in index().entries if e.id.casefold() in wanted), None)


def find(app_id: str) -> Entry | None:
    """The entry a window's or a process's app id belongs to (id, StartupWMClass, program)."""
    by_key = index().by_key
    return next((by_key[k] for k in forms(app_id) if k in by_key), None)

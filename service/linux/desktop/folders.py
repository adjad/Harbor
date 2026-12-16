"""The person's own folders (Downloads, Documents...) under the names their language gave them.

`~/.config/user-dirs.dirs` maps each folder to a path. It is read as data: its lines are
shell syntax, but nothing here runs a shell, and a value that would need one is ignored.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_KEYS = {"DESKTOP": "desktop", "DOCUMENTS": "documents", "DOWNLOAD": "downloads",
         "PICTURES": "pictures", "MUSIC": "music", "VIDEOS": "videos",
         "PUBLICSHARE": "public", "TEMPLATES": "templates"}
# What each folder is called when the file doesn't say.
_ENGLISH = {"desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
            "pictures": "Pictures", "music": "Music", "videos": "Videos",
            "public": "Public", "templates": "Templates"}
_ALIASES = {"download": "downloads", "document": "documents", "picture": "pictures",
            "video": "videos", "movies": "videos", "publicshare": "public"}
_LINE = re.compile(r"""^XDG_([A-Z]+)_DIR\s*=\s*(?:"((?:[^"\\]|\\.)*)"|'([^']*)')\s*(?:#.*)?$""")

_cache: dict[tuple, dict[str, Path]] = {}


def _home() -> Path:
    return Path.home()


def _config_file() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "")
    return (Path(base) if base and os.path.isabs(base) else _home() / ".config") / "user-dirs.dirs"


def _value(quoted: str, single: bool, home: str) -> str | None:
    """The path a quoted value stands for, or None when it needs more than $HOME to say."""
    if single:
        return quoted if os.path.isabs(quoted) else None
    out, i = [], 0
    while i < len(quoted):
        c = quoted[i]
        if c == "\\" and i + 1 < len(quoted):
            out.append(quoted[i + 1])       # an escaped character stands for itself
            i += 2
        elif c == "$":
            m = re.match(r"\$(?:HOME|\{HOME\})(?=/|$)", quoted[i:]) if not out else None
            if not m:
                return None                 # any other expansion or substitution
            out.append(home)
            i += m.end()
        elif c == "`":
            return None
        else:
            out.append(c)
            i += 1
    path = "".join(out)
    return path if os.path.isabs(path) and "\0" not in path else None


def _parse(text: str, home: str) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for line in text.splitlines():
        m = _LINE.match(line.strip())
        if not m or m.group(1) not in _KEYS:
            continue
        path = _value(m.group(2) if m.group(2) is not None else m.group(3), m.group(2) is None, home)
        if path is None:
            continue
        path = os.path.normpath(path)
        # xdg-user-dirs points a folder it turned off at the home folder itself.
        found[_KEYS[m.group(1)]] = Path(path) if path != os.path.normpath(home) else Path("")
    return found


def user_folders() -> dict[str, Path]:
    """{desktop, documents, downloads, pictures, music, videos, public, templates} -> path.
    A folder the person turned off is left out; one the file doesn't mention is the English
    name when that exists."""
    home = str(_home())
    config = _config_file()
    try:
        info = config.stat()
        key = (str(config), info.st_mtime_ns, info.st_size, home)
    except OSError:
        key = (str(config), None, None, home)
    if key not in _cache:
        try:
            parsed = _parse(config.read_text("utf-8", "replace"), home) if key[1] is not None else {}
        except OSError:
            parsed = {}
        _cache.clear()
        _cache[key] = parsed
    parsed = _cache[key]
    out = {name: path for name, path in parsed.items() if path != Path("")}
    for name, english in _ENGLISH.items():
        if name not in parsed and (_home() / english).is_dir():
            out[name] = _home() / english
    return out


def _key(name: str) -> str | None:
    word = name.strip().casefold()
    word = _ALIASES.get(word, word)
    return word if word in _ENGLISH else None


def folder(name: str) -> Path | None:
    """The folder called "Downloads", "downloads" or "~/Downloads", wherever it really is."""
    word = name.strip().rstrip("/")
    if word == "~" or word.startswith("~/"):
        word = word[2:]
    key = _key(word)
    return user_folders().get(key) if key else None


def localized(path: str) -> str:
    """"~/Downloads/x" with the folder's real name when ~/Downloads isn't there but the
    localized one is. Anything else comes back as it was."""
    home = str(_home())
    if path == "~" or path.startswith("~/"):
        rest = path[2:]
    elif path.startswith(home + "/"):
        rest = path[len(home) + 1:]
    else:
        return path
    first, _, tail = rest.partition("/")
    key = _key(first) if first else None
    if key is None or os.path.lexists(os.path.join(home, first)):
        return path
    real = user_folders().get(key)
    if real is None or not real.is_dir():
        return path
    return os.path.join(str(real), tail) if tail else str(real)

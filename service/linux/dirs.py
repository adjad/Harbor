"""The person's folders by their xdg-user-dirs names: Downloads may be called Telechargements.

Reads $XDG_CONFIG_HOME/user-dirs.dirs as text and never runs a shell or the xdg-user-dir
program. A folder the file leaves out or switches off (set to the home folder itself) is the
English name under home.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

# name -> (the key in user-dirs.dirs, the English folder under home)
_DIRS = {
    "desktop": ("DESKTOP", "Desktop"),
    "documents": ("DOCUMENTS", "Documents"),
    "downloads": ("DOWNLOAD", "Downloads"),
    "pictures": ("PICTURES", "Pictures"),
    "music": ("MUSIC", "Music"),
    "videos": ("VIDEOS", "Videos"),
    "templates": ("TEMPLATES", "Templates"),
    "public": ("PUBLICSHARE", "Public"),
}
_BY_ENGLISH = {english: name for name, (_, english) in _DIRS.items()}
_LINE = re.compile(r'^\s*XDG_([A-Z]+)_DIR\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:#.*)?$')


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _config_home() -> Path:
    configured = os.environ.get("XDG_CONFIG_HOME", "")
    return Path(configured) if configured.startswith("/") else _home() / ".config"


def _value(raw: str, home: Path) -> Path | None:
    """One quoted value as a path: "$HOME/x" or absolute, with shell escapes undone.
    Any other use of $ is not expanded, and the entry is skipped."""
    out: list[str] = []
    at = 0
    if raw == "$HOME" or raw.startswith("$HOME/"):
        out.append(str(home))
        at = 5
    while at < len(raw):
        char = raw[at]
        if char == "\\" and at + 1 < len(raw):
            out.append(raw[at + 1])
            at += 2
            continue
        if char == "$":
            return None
        out.append(char)
        at += 1
    text = "".join(out)
    return Path(os.path.normpath(text)) if text.startswith("/") else None


def _configured() -> dict[str, Path]:
    home = _home()
    try:
        lines = (_config_home() / "user-dirs.dirs").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    keys = {key: name for name, (key, _) in _DIRS.items()}
    found: dict[str, Path] = {}
    for line in lines:
        match = _LINE.match(line)
        if not match or match.group(1) not in keys:
            continue
        name = keys[match.group(1)]
        path = _value(match.group(2), home)
        if path is None or path == home:            # unreadable, or switched off
            found.pop(name, None)                   # a later line wins, as in the shell
        else:
            found[name] = path
    return found


def user_dir(name: str) -> Path:
    """The folder called `name` (desktop, documents, downloads, pictures, music, videos,
    templates, public). ValueError for any other name."""
    if name not in _DIRS:
        raise ValueError(f"unknown folder {name!r}")
    return _configured().get(name) or _home() / _DIRS[name][1]


def _localised(path: str) -> str | None:
    """`path` with its English-named home folder replaced by the configured one, when the
    English one is not there and the configured one is; None when that changes nothing. What
    follows the folder stays as it was written: a "/" at the end means "into this folder"."""
    first = path[2:].partition("/")[0] if path.startswith("~/") else ""
    name = _BY_ENGLISH.get(first)
    if name is None or (_home() / first).is_dir():
        return None
    rest = path[2 + len(first):]
    if ".." in rest.split("/"):
        return None             # "~/Downloads/.." means home; after the swap it would mean the folder above
    configured = user_dir(name)
    if configured == _home() / first or not configured.is_dir():
        return None
    moved = str(configured) + rest
    inside = os.path.realpath(configured)
    if not os.path.realpath(moved).startswith(inside.rstrip("/") + "/") and os.path.realpath(moved) != inside:
        return None             # a link on the way leads out of it: left as written, for the usual checks
    return moved


def resolve(path: str) -> Path:
    """`path` with ~ expanded. A path in one of the English-named home folders goes to the
    configured folder when the English one is not there and the configured one is."""
    return Path(_localised(path) or os.path.expanduser(path))


# tool -> its arguments that hold a path on this computer, or a pattern that may start with one,
# or a list of paths. Whoever turns on another tool that takes a path adds it.
_PATH_ARGS = {
    "list_dir": ("path",), "read_file": ("path",), "write_file": ("path",), "write_document": ("path",),
    "spreadsheet_ops": ("path",), "screen_capture": ("path",), "move_path": ("source", "destination"),
    "open_app": ("target",), "find_files": ("folder",), "organize_files": ("pattern", "folder", "destination"),
    "save_email_attachment": ("folder",), "text_to_speech": ("save_to",),
    "create_tool": ("read_scopes", "write_scopes"),
}


def in_args(tool: str, args: object) -> object:
    """`args` with "~/Downloads/..." pointing at this person's own Downloads folder, whatever it
    is called. Done once, before the safety check, so the check, the card and the tool all see
    the same real path. Anything else is returned as it came."""
    if not isinstance(args, dict):
        return args
    moved = {}
    for name in _PATH_ARGS.get(tool, ()):
        value = args.get(name)
        if isinstance(value, str) and (path := _localised(value)) is not None:
            moved[name] = path
        elif isinstance(value, list):           # create_tool's folders: each item as one path
            items = [_localised(item) if isinstance(item, str) else None for item in value]
            if any(item is not None for item in items):
                moved[name] = [new if new is not None else old for new, old in zip(items, value)]
    return {**args, **moved} if moved else args

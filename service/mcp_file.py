"""~/.moe/mcp.json: whether Harbor may act on it, and why not. Only looks: it imports nothing
that creates Harbor's data folder or opens a store, so `harbor doctor` can use it too
(service/linux/features/mcp.py). The MCP manager itself is service/mcp."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from service.paths import MOE_DIR

CONFIG_PATH = MOE_DIR / "mcp.json"
_LIMIT_BYTES = 1024 * 1024


def owned(path: Path) -> tuple[str | None, str]:
    """(mcp.json's text, "") or (None, why it isn't used); why is "" when it is absent.

    Every server in it is a command Harbor runs, so the file must be the person's own:
    a regular file (not a symlink, which could point anywhere), owned by this user,
    and writable by no one else (group or world write would let another account
    choose the commands). Harbor itself writes it 0600 (service/google_workspace.py).

    On Linux a file the person wrote is usually group-writable: most distributions give
    each account a group of its own and a umask of 002, so a new file is 0664. That
    group write is allowed only when the group is that private group (own_group).
    World write never is."""
    where = shown(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, ""
    except OSError:                       # a symlink (ELOOP), or unreadable
        if path.is_symlink():
            return None, f"{where} is a link to another file, so Harbor doesn't use it. Put the file itself there."
        return None, f"Harbor can't read {where}."
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, f"{where} isn't a plain file, so Harbor doesn't use it."
        if info.st_uid != os.getuid():
            return None, f"{where} belongs to another account, so Harbor doesn't use it."
        if info.st_mode & 0o002 or (info.st_mode & 0o020 and not own_group(info.st_gid)):
            return None, (f"Other accounts can change {where}, so Harbor doesn't use it. "
                          f"Run: chmod 600 {where}")
        if info.st_size > _LIMIT_BYTES:
            return None, f"{where} is too large, so Harbor doesn't use it."
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(_LIMIT_BYTES + 1)
        if len(data) > _LIMIT_BYTES:
            return None, f"{where} is too large, so Harbor doesn't use it."
        try:
            return data.decode("utf-8"), ""
        except UnicodeDecodeError:
            return None, f"{where} isn't readable text, so Harbor doesn't use it."
    finally:
        os.close(fd)


def shown(path: Path) -> str:
    """The path as the person would type it: ~/.moe/mcp.json."""
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def own_group(gid: int) -> bool:
    """True only on Linux, for the person's own private group: their primary group, with
    the same number as their account and their name, and no other member listed. The number
    has to match because a directory service (sssd, LDAP) may not list every account in a
    group; a group made for one account by useradd has that account's number. Anything that
    can't be looked up is treated as shared. Never on the Mac, where new files get the
    folder's group (staff)."""
    from service.hostplatform import IS_LINUX
    if not IS_LINUX:
        return False
    try:
        import grp
        import pwd
        uid = os.getuid()
        me = pwd.getpwuid(uid)
        group = grp.getgrgid(gid)
    except (ImportError, KeyError, OSError):
        return False
    return (gid == uid and gid == me.pw_gid and group.gr_name == me.pw_name
            and all(member == me.pw_name for member in group.gr_mem))


def _servers(path: Path) -> tuple[dict, str]:
    """(the server list, "") or ({}, why it can't be read); ({}, "") when there is no file."""
    text, why = owned(path)
    if text is None:
        return {}, why
    try:
        data = json.loads(text)
    except ValueError:
        return {}, f"{shown(path)} isn't valid JSON, so Harbor doesn't start the servers in it."
    servers = data.get("servers", {}) if isinstance(data, dict) else None
    if not isinstance(servers, dict):
        return {}, f'{shown(path)} has no "servers" list Harbor can read.'
    return servers, ""


def problem(path: Path) -> str:
    """Why the servers in mcp.json, or some of them, can't be started, in one sentence, or
    "" when nothing stops them (the file is absent, or it is the person's own and every
    entry in its server list reads as a server)."""
    servers, why = _servers(path)
    if why:
        return why
    unread = [str(name) for name, entry in servers.items() if not isinstance(entry, dict)]
    if not unread:
        return ""
    names = ", ".join(f"“{name}”" for name in unread[:3]) + (" and others" if len(unread) > 3 else "")
    return f"Harbor can't read {names} in {shown(path)}, so it doesn't start {'it' if len(unread) == 1 else 'them'}."


def enabled(path: Path) -> list[str]:
    """The servers mcp.json turns on, by name, whether or not they started."""
    return [name for name, entry in _servers(path)[0].items()
            if isinstance(entry, dict) and entry.get("enabled", True)]

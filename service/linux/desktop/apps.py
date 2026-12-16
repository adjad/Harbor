"""Opening, quitting and listing apps on a Linux desktop.

Apps are found in the Desktop Entry files (entries.py) and started through `gio launch`, or,
without it, from the entry's own Exec line expanded here into an argument list. A result for
something that did not happen is a whole sentence in parentheses.
"""
from __future__ import annotations

import difflib
import os
import re
import secrets
import signal
import stat
import subprocess
import threading
import time
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from service.linux import bus
from service.linux.desktop import entries, proc, windows
from service.linux.desktop import session as sessions
from service.linux.desktop.entries import Entry, _program
from service.linux.desktop.session import is_harbor
from service.linux.desktop.windows import Window, WindowError

PROC = "/proc"          # tests point this at a made-up tree
_WAIT_SECONDS = 3.0
_POLL_SECONDS = 0.1


# -- small helpers ---------------------------------------------------------------------

def _text(value: str, limit: int = 80) -> str:
    """Untrusted text made safe for a sentence: no control characters, one line, bounded."""
    clean = "".join(" " if unicodedata.category(c).startswith(("C", "Z")) else c for c in str(value))
    clean = " ".join(clean.split())
    return clean if len(clean) <= limit else clean[:limit - 3].rstrip() + "..."


def _shown_target(value: str, limit: int = 200) -> str:
    """A file or link for a sentence, as _text, but a long one loses its middle, not its end:
    the file name is the part a person needs to see."""
    clean = _text(value, len(str(value)) + 1)
    if len(clean) <= limit:
        return clean
    tail = (limit - 3) // 2
    return clean[:limit - 3 - tail] + "..." + clean[-tail:]


def _fold(value: str) -> str:
    folded = " ".join(str(value).casefold().split())
    return folded[4:] if folded.startswith("the ") else folded


def _last(app_id: str) -> str:
    return app_id.rsplit(".", 1)[-1]


# -- what a spoken name means ------------------------------------------------------------

# Words for "whatever I use for this": the desktop's default for it is the app.
_PRIMARY = {
    "browser": "browser", "web browser": "browser", "internet browser": "browser",
    "files": "files", "file manager": "files", "file browser": "files",
    "mail": "mail", "email": "mail", "e-mail": "mail", "mail client": "mail",
    "email client": "mail", "terminal": "terminal", "console": "terminal",
}
# Names from other desktops, used only when nothing installed answers to them.
_FALLBACK = {"safari": "browser", "chrome": "browser", "google chrome": "browser",
             "finder": "files", "apple mail": "mail"}
_DEFAULT_WORDS = {"default", "default app", "default application", "the default app", "file",
                  "link", "url", "it", "this"}
_HANDLERS = {
    "browser": (["xdg-settings", "get", "default-web-browser"],
                ["xdg-mime", "query", "default", "x-scheme-handler/https"]),
    "files": (["xdg-mime", "query", "default", "inode/directory"],),
    "mail": (["xdg-mime", "query", "default", "x-scheme-handler/mailto"],),
}
_CATEGORY = {"browser": ("WebBrowser", "x-scheme-handler/https"),
             "files": ("FileManager", "inode/directory"),
             "mail": ("Email", "x-scheme-handler/mailto"),
             "terminal": ("TerminalEmulator", "")}


def _handler(argv: list[str]) -> str:
    if not proc.which(argv[0]):
        return ""
    result = proc.run(argv, timeout=3.0)
    first = result.out.strip().splitlines()[0].strip() if result.ok and result.out.strip() else ""
    return first if first.endswith(".desktop") else ""


def _default_for(kind: str, shown: list[Entry], probe: bool) -> list[Entry]:
    if probe:
        for argv in _HANDLERS.get(kind, ()):
            found = entries.by_id(_handler(argv)) if _handler(argv) else None
            if found:
                return [found]
    category, mime = _CATEGORY[kind]
    found = [e for e in shown if category in e.categories or (mime and mime in e.mimes)]
    if kind == "terminal":
        plain = [e for e in found if _fold(e.name) in ("terminal", "console")]
        found = plain or found
    return found


def resolve(name: str, probe: bool = True) -> list[Entry]:
    """The entries `name` means, best match first: several when they are equally good.
    With `probe` False no program is run (a safety decision calls this)."""
    q = _fold(name)
    if "/" in q:
        q = q.rsplit("/", 1)[-1]
    if not q:
        return []
    shown = entries.shown()
    if q in _PRIMARY and (hit := _default_for(_PRIMARY[q], shown, probe)):
        return hit
    qs = entries.forms(q)
    words = lambda e: [w for n in e.names for w in n.casefold().split()]  # noqa: E731
    tiers = (
        lambda e: q in [_fold(n) for n in e.names],
        lambda e: any(f in (e.id.casefold(), _last(e.id).casefold(), e.wm_class.casefold(),
                                _program(e.exec).casefold()) for f in qs),
        lambda e: q in [_fold(x) for x in (*e.generic, *e.keywords)],
        lambda e: any(_fold(n).startswith(q) for n in e.names) or e.id.casefold().startswith(q),
        lambda e: len(q) >= 3 and any(w.startswith(q) for w in words(e)),
    )
    for tier in tiers:
        if hit := [e for e in shown if tier(e)]:
            return hit
    if q in _FALLBACK:
        return _default_for(_FALLBACK[q], shown, probe)
    return []


def _labels(found: list[Entry]) -> str:
    names = [_text(e.name, 40) for e in found]
    shown = [f"{n} ({_text(e.id, 40)})" if names.count(n) > 1 else n
             for n, e in zip(names, found, strict=True)]
    extra = len(shown) - 5
    return ", ".join(shown[:5]) + (f" and {extra} more" if extra > 0 else "")


def _ask(q: str, found: list[Entry]) -> str:
    return f"(More than one app matches '{_text(q, 40)}': {_labels(found)}. Which one do you mean?)"


def _none(q: str) -> str:
    wanted = _fold(q)
    names = sorted({e.name for e in entries.shown()})
    close = [n for n in names if wanted in n.casefold()][:5]
    for n in difflib.get_close_matches(wanted, [n.casefold() for n in names], n=5, cutoff=0.6):
        pretty = next(x for x in names if x.casefold() == n)
        if pretty not in close and len(close) < 5:
            close.append(pretty)
    hint = f" Close names: {', '.join(_text(n, 40) for n in close)}." if close else ""
    return f"(I couldn't find an app called '{_text(q, 40)}'.{hint})"


# -- the targets of open_app -----------------------------------------------------------------

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_REFUSED_DESKTOP = ("(I won't open a .desktop file: it would start whatever program it names. "
                    "Tell me the app's name instead.)")


# Files the desktop's default opener would run rather than show: a launcher, a Java archive,
# a Windows program (run through Wine) or an AppImage. By their name...
# Installers (.deb, .flatpak...) are here too: they would install software. Scripts are caught
# below only when marked as runnable, so a script can still be opened in an editor.
_RUNNABLE_SUFFIXES = (".desktop", ".kdesktop", ".jar", ".jnlp", ".exe", ".msi", ".bat", ".cmd",
                      ".com", ".scr", ".pif", ".url", ".appimage", ".run", ".bin", ".deb", ".rpm",
                      ".flatpak", ".flatpakref", ".flatpakrepo", ".snap")
_REFUSED_RUNNABLE = ("(I won't hand {name} to the default app: opening it would run it as a "
                     "program. Tell me which app should open it, or open it yourself.)")


# A launcher's first heading, in any case: Desktop Entry files, KDE's older ones, and Windows
# Internet shortcuts, which Wine's opener follows to whatever they point at.
_RUNNABLE_HEADINGS = (b"[desktop entry]", b"[kde desktop entry]", b"[internetshortcut]")


def _runnable(path: str) -> bool:
    """...or by what is inside: the opener goes by the contents when the name says nothing.
    A launcher or Internet shortcut, a Linux or Windows program, or a script marked as runnable."""
    if any(p.casefold().endswith(_RUNNABLE_SUFFIXES) for p in (path, os.path.realpath(path))):
        return True
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    with os.fdopen(handle, "rb") as file:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode):
            return False
        head = file.read(8192)
    if head.startswith((b"\x7fELF", b"MZ")) or (head.startswith(b"#!") and info.st_mode & 0o111):
        return True
    for line in head.lstrip(b"\xef\xbb\xbf").splitlines():
        line = line.strip()
        if line and not line.startswith((b"#", b";")):
            return line.lower() in _RUNNABLE_HEADINGS
    return False


def _is_url(target: str) -> bool:
    m = _SCHEME.match(target)
    return bool(m) and len(m.group(1)) > 1


def _target(target: str | None) -> tuple[str, str]:
    """(what to hand the app, "") or ("", a sentence). A link keeps its scheme; a path is
    made absolute and must exist, so it can never be read as an option."""
    value = (target or "").strip()
    if not value:
        return "", ""
    if len(value) > 2000 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        return "", "(That link or path has characters I won't hand to an app.)"
    if value.split("?")[0].split("#")[0].rstrip("/").casefold().endswith(".desktop"):
        return "", _REFUSED_DESKTOP
    if _is_url(value):
        if not value.casefold().startswith("file:"):
            return value, ""
        parts = urlparse(value)
        if parts.netloc not in ("", "localhost"):
            return "", "(I can only open files that are on this computer.)"
        value = unquote(parts.path)
    try:
        from service.tools.builtin import _wrong_account_path
        if (message := _wrong_account_path(value)):
            return "", message
    except ImportError:
        pass
    path = os.path.abspath(os.path.expanduser(value))
    if not os.path.exists(path):
        return "", f"(There is no file or folder at {_text(path, 100)}.)"
    if os.path.realpath(path).casefold().endswith(".desktop"):
        return "", _REFUSED_DESKTOP
    return path, ""


# -- Exec lines ---------------------------------------------------------------------------------

def split_exec(command: str) -> list[str] | None:
    """The Exec value as an argument list, by the Desktop Entry quoting rules (a double quote
    groups; inside one, a backslash escapes " ` $ and \\). None for an unclosed quote."""
    args: list[str] = []
    now: list[str] = []
    have = quoted = False
    at = 0
    while at < len(command):
        c = command[at]
        if quoted:
            if c == '"':
                quoted = False
            elif c == "\\" and at + 1 < len(command) and command[at + 1] in '"`$\\':
                at += 1
                now.append(command[at])
            else:
                now.append(c)
        elif c == '"':
            quoted = have = True
        elif c in " \t":
            if have or now:
                args.append("".join(now))
                now, have = [], False
        else:
            now.append(c)
        at += 1
    if quoted:
        return None
    if have or now:
        args.append("".join(now))
    return args


_DROPPED = set("dDnNvm")      # deprecated field codes
_CODE = re.compile(r"%(.)", re.S)


def expand_exec(entry: Entry, target: str | None = None) -> list[str] | None:
    """The argument list to start `entry`, with its field codes filled in. None when the line
    is malformed, uses a code that does not exist, or needs a local file and was given a link."""
    words = split_exec(entry.exec)
    if not words:
        return None
    out: list[str] = []
    for word in words:
        if word == "%i":
            out += ["--icon", entry.icon] if entry.icon else []
            continue
        emptied = False

        def fill(m: re.Match) -> str:
            nonlocal emptied
            code = m.group(1)
            if code in "fFuU":
                if not target or (code in "fF" and _is_url(target)):
                    emptied = True
                    if target:
                        raise ValueError
                return target or ""
            if code == "%":
                return "%"
            if code == "c":
                return entry.name
            if code == "k":
                return entry.path
            if code == "i":
                return entry.icon
            if code in _DROPPED:
                emptied = True
                return ""
            raise ValueError
        try:
            made = _CODE.sub(fill, word)
        except ValueError:
            return None
        if not emptied:
            out.append(made)
    return out or None


# -- starting a program ------------------------------------------------------------------------------

def _user_manager() -> bool:
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    return bool(runtime) and bool(proc.which("systemd-run")) and \
        os.path.exists(os.path.join(runtime, "systemd", "private"))


def _unit_escape(value: str) -> str:
    """systemd's own escaping, so an app id that has "-" in it stays one part of a unit name."""
    return "".join(c if c.isalnum() and c.isascii() or c in ":_." else f"\\x{ord(c):02x}"
                   for c in value)


def _spawn(argv: list[str], cwd: str = "") -> str:
    """Start a program that stays running, in its own session. "" when it started, else why not.
    (proc.run waits for the program to end, which an app does not.)"""
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True,
                                 cwd=cwd if cwd and os.path.isdir(cwd) else None)
    except (OSError, ValueError) as exc:
        return _text(str(exc), 120)
    threading.Thread(target=child.wait, name="harbor-app-wait", daemon=True).start()
    try:
        code = child.wait(timeout=0.3)
    except subprocess.TimeoutExpired:
        return ""
    return "" if code == 0 else f"it stopped with code {code}"


def _dbus_name(app_id: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][\w-]*(\.[\w-]+)+", app_id))


def _object_path(app_id: str) -> str:
    return "/" + app_id.replace(".", "/").replace("-", "_")


def _activate(entry: Entry, target: str) -> str:
    """Start an app that has no Exec line by calling it over D-Bus, as the spec says to."""
    if not _dbus_name(entry.id):
        return "its entry has no command to run"
    try:
        with bus.connect() as session:
            call = (entry.id, _object_path(entry.id), "org.freedesktop.Application")
            if target:
                uri = target if _is_url(target) else "file://" + target
                session.call(*call, "Open", "asa{sv}", ([uri], {}))
            else:
                session.call(*call, "Activate", "a{sv}", ({},))
    except bus.BusError as exc:
        return _text(exc.message, 120)
    return ""


def _own_launch(entry: Entry, target: str) -> str:
    """Launch without gio. "" when the app was started, else why not."""
    if not entry.exec:
        return _activate(entry, target)
    argv = expand_exec(entry, target)
    if argv is None:
        return "its launch command is not one Harbor can run"
    if entry.terminal:
        terminal = proc.which("xdg-terminal-exec")
        if not terminal:
            return "it runs in a terminal window and Harbor found no terminal to use"
        argv = [terminal, *argv]
    program = argv[0]
    if "/" not in program and not proc.which(program):
        return f"{_text(program, 40)} is not installed"
    if _user_manager():
        unit = f"app-harbor-{_unit_escape(entry.id)}-{secrets.token_hex(4)}"
        argv = [proc.which("systemd-run"), "--user", "--scope", "--slice=app.slice",
                f"--unit={unit}", "--quiet", "--", *argv]
    return _spawn(argv, entry.workdir)


def _opened(name: str, target: str) -> str:
    return f"opened {_text(name, 60)}" + (f" with {_shown_target(target)}" if target else "")


def _launch(entry: Entry, target: str) -> str:
    gio = proc.which("gio")
    if gio:
        result = proc.run([gio, "launch", "--", entry.path, *([target] if target else [])],
                          timeout=10.0)
        if result.ok:
            return _opened(entry.name, target)
        if result.code != 127:
            return f"(Couldn't open {_text(entry.name, 40)}: {_text(result.why, 120)}.)"
    why = _own_launch(entry, target)
    return _opened(entry.name, target) if not why else f"(Couldn't open {_text(entry.name, 40)}: {why}.)"


def _open_plain(target: str) -> str:
    """A file or a link with no app named: whatever the desktop opens it with."""
    for argv in ([["gio", "open", "--", target]], [["xdg-open", target]]):
        program = proc.which(argv[0][0])
        if not program:
            continue
        result = proc.run([program, *argv[0][1:]], timeout=10.0)
        if result.ok:
            return f"opened {_shown_target(target)}"
        return f"(Couldn't open that: {_text(result.why, 120)}.)"
    return "(Harbor needs the glib tools (gio) or xdg-utils to open files and links.)"


# -- is it already open? ---------------------------------------------------------------------------------

def _keys(entry: Entry) -> set[str]:
    return {k.casefold() for k in (entry.id, _last(entry.id), entry.wm_class, _program(entry.exec),
                                   *entry.names) if k}


def _window_is(window: Window, entry: Entry) -> bool:
    return any(f in _keys(entry) for f in entries.forms(window.app_id)) if window.app_id else False


def _windows_of(entry: Entry | None, pids: set[int] = frozenset(),
                wanted: str = "") -> tuple[object, list[Window]]:
    """(the window backend, its windows of this app), or (None, [])."""
    try:
        backend = windows.backend()
        mine = [w for w in backend.list() if not w.harbor and (
            window_matches(w, wanted) if entry is None else
            _window_is(w, entry) or (w.pid and w.pid in pids))]
    except (WindowError, OSError):
        return None, []
    return backend, mine


def _focus(entry: Entry) -> str:
    """Bring the app's window forward if it has one: "" when nothing was done, else how it
    went, for the end of the sentence."""
    backend, mine = _windows_of(entry)
    target = windows.front(mine) if mine else None
    if backend is None or target is None:
        return ""
    try:
        backend.focus(target)
        deadline = time.monotonic() + 1.0
        while True:
            if any(w.id == target.id and w.focused for w in backend.list()):
                return " (it was already open, so I brought its window to the front)"
            if time.monotonic() >= deadline:
                return " (it was already open; I asked for its window to come to the front)"
            time.sleep(_POLL_SECONDS)
    except (WindowError, OSError):
        return ""


def open_app(name: str, target: str | None = None) -> str:
    """Open an app by name, optionally with a file or link. Starts "opened " on success."""
    q = _text(name or "", 120)
    value, problem = _target(target)
    if problem:
        return problem
    if not q or _fold(q) in _DEFAULT_WORDS:
        if value and not _is_url(value) and _runnable(value):
            return _REFUSED_RUNNABLE.format(name=_text(os.path.basename(value), 60))
        return _open_plain(value) if value else "(Which app should I open?)"
    if _PRIMARY.get(_fold(q)) == "terminal" and not value and proc.which("xdg-terminal-exec"):
        why = _spawn([proc.which("xdg-terminal-exec")])
        return "opened the terminal" if not why else f"(Couldn't open a terminal: {why}.)"
    found = resolve(q)
    if not found:
        return _none(q)
    if len(found) > 1:
        return _ask(q, found)
    entry = found[0]
    if value and not entry.takes_target:
        return f"({_text(entry.name, 40)} can't be given a file or a link.)"
    if not value and (said := _focus(entry)):
        return f"opened {_text(entry.name, 60)}{said}"
    return _launch(entry, value)


# -- processes -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Proc:
    pid: int
    unit: str       # the app id its systemd unit names, or ""
    exe: str        # executable's file name
    comm: str


_UNIT = re.compile(r"^app-.+\.(scope|service)$")
_RANDOM = re.compile(r"\d+|[0-9a-f]{6,}")


def _unescape_unit(part: str) -> str:
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), part)


def unit_app_id(unit: str) -> str:
    """The application id in a unit like app-gnome-org.gnome.Nautilus-1234.scope. "-" separates
    the parts and is written \\x2d inside an id, so split first and unescape after. The optional
    launcher comes first and the optional random number last."""
    body = unit[4:].rsplit(".", 1)[0]
    if "@" in body:
        parts = body.split("@", 1)[0].split("-")
    else:
        parts = body.split("-")
        if len(parts) > 1 and _RANDOM.fullmatch(parts[-1]):
            parts.pop()
    return _unescape_unit(parts[-1]) if parts else ""


def _cgroup_unit(text: str) -> str:
    found = ""
    for line in text.splitlines():
        for part in line.rpartition(":")[2].split("/"):
            if _UNIT.match(part):
                found = part
    return unit_app_id(found) if found else ""


def _read_proc(pid: int) -> _Proc | None:
    """The process if it is this user's and can be read, else None."""
    base = f"{PROC}/{pid}"
    try:
        if os.stat(base).st_uid != os.getuid():
            return None
        with open(f"{base}/cgroup", encoding="utf-8", errors="replace") as fh:
            unit = _cgroup_unit(fh.read(65536))
    except OSError:
        return None
    try:
        exe = os.path.basename(os.readlink(f"{base}/exe")).removesuffix(" (deleted)")
    except OSError:
        exe = ""
    try:
        with open(f"{base}/comm", encoding="utf-8", errors="replace") as fh:
            comm = fh.read(64).strip()
    except OSError:
        comm = ""
    return _Proc(pid, unit, exe, comm)


def _scan() -> list[_Proc]:
    try:
        names = os.listdir(PROC)
    except OSError:
        return []
    found = (_read_proc(int(n)) for n in names if n.isdigit())
    return [p for p in found if p is not None]


# The desktop's own programs: ending one of these ends the person's session or their screen.
_SHELLS = frozenset({
    "gnome-shell", "gnome-session", "gnome-session-binary", "mutter", "gdm", "gdm3", "kwin_wayland",
    "kwin_x11", "plasmashell", "ksmserver", "plasma_session", "sway", "swaybg", "hyprland", "niri",
    "xfwm4", "xfce4-panel", "xfce4-session", "xfdesktop", "cosmic-comp", "cosmic-panel",
    "cosmic-session", "xorg", "xwayland", "wayfire", "labwc", "river", "i3", "openbox", "budgie-wm",
    "budgie-panel", "cinnamon", "cinnamon-session", "muffin", "mate-panel", "marco", "lxqt-session",
    "lxqt-panel", "systemd", "dbus-daemon", "dbus-broker", "login", "sshd", "pipewire", "wireplumber",
    "waybar", "gjs", "ptyxis-agent", "polkitd", "init",
})
_SHELL_WORDS = frozenset({"gnome shell", "shell", "the shell", "desktop", "the desktop", "panel",
                          "compositor", "window manager", "plasma", "plasma shell", "kwin", "mutter",
                          "sway", "hyprland", "niri", "cosmic", "xorg", "systemd"} | set(_SHELLS))
_HARBOR_WORDS = frozenset({"harbor", "harbor assistant", "harbour"})


def _stat_fields(pid: int) -> list[str]:
    try:
        with open(f"{PROC}/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            return fh.read(4096).rpartition(")")[2].split()
    except OSError:
        return []


def _untouchable() -> set[int]:
    """Harbor itself, everything that started it, and the leader of its login session."""
    me = os.getpid()
    safe = {0, 1, me, os.getppid()}
    own = _stat_fields(me)
    if len(own) > 3 and own[3].isdigit():
        safe.add(int(own[3]))                   # the session id is the session leader's pid
    pid = me
    for _ in range(64):                         # each parent in turn
        fields = _stat_fields(pid)
        if len(fields) < 2 or not fields[1].isdigit() or int(fields[1]) <= 1:
            break
        pid = int(fields[1])
        safe.add(pid)
    return safe


def _is_protected(p: _Proc, safe: set[int]) -> bool:
    return (p.pid in safe or p.comm.casefold() in _SHELLS or p.exe.casefold() in _SHELLS
            or is_harbor(p.unit)
            or p.exe.casefold().startswith("harbor") or p.comm.casefold().startswith("harbor"))


def _procs_of(entry: Entry | None) -> list[_Proc]:
    """This user's processes that are this app: its systemd unit names it, or it runs the
    program the entry runs. With no entry nothing is matched: a bare name such as "bash" must
    never stand for the person's own shells."""
    if entry is None:
        return []
    program = _program(entry.exec).casefold()
    ids = {entry.id.casefold(), _last(entry.id).casefold()}
    return [p for p in _scan() if p.unit.casefold() in ids
            or (p.unit and entries.find(p.unit) == entry)
            or (program and program in (p.exe.casefold(), p.comm.casefold()))]


def _terminate(p: _Proc) -> bool:
    """SIGTERM to `p` if it is still the same process. A pidfd keeps a pid that was reused
    meanwhile from being signalled. False when it was already gone."""
    opener = getattr(os, "pidfd_open", None)
    sender = getattr(signal, "pidfd_send_signal", None)
    if opener is None or sender is None:
        now = _read_proc(p.pid)
        if now != p:
            return False
        try:
            os.kill(p.pid, signal.SIGTERM)
        except ProcessLookupError:
            return False
        return True
    try:
        fd = opener(p.pid)
    except ProcessLookupError:
        return False
    try:
        if _read_proc(p.pid) != p:      # read after the fd exists: the fd now names this process
            return False
        sender(fd, signal.SIGTERM)
        return True
    except ProcessLookupError:
        return False
    finally:
        os.close(fd)


# -- quit_app -------------------------------------------------------------------------------------------------------

def _ask_to_quit_over_dbus(entry: Entry | None) -> bool | None:
    """True when the app's own quit action was activated, False when it failed, None when the
    app offers none."""
    if entry is None or not _dbus_name(entry.id):
        return None
    path = _object_path(entry.id)
    try:
        with bus.connect() as session:
            if not session.has(entry.id):
                return None
            actions = session.call(entry.id, path, "org.gtk.Actions", "List")[0]
            if "quit" not in actions:
                return None
            session.call(entry.id, path, "org.gtk.Actions", "Activate", "sava{sv}", ("quit", [], {}))
            return True
    except bus.BusError:
        return None


def _wait(alive) -> bool:
    """True once `alive()` is false, within the time allowed."""
    deadline = time.monotonic() + _WAIT_SECONDS
    while alive():
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_SECONDS)
    return True


def quit_app(name: str) -> str:
    """Ask an app to quit, the gentlest way that works. Starts "asked " when it was asked."""
    q = _text(name or "", 120)
    if not q:
        return "(Which app should I quit?)"
    folded = _fold(q)
    if folded in _HARBOR_WORDS:
        return "(I won't quit Harbor itself.)"
    if folded in _SHELL_WORDS:
        return "(I won't quit the desktop's own shell.)"
    found = resolve(q)
    if len(found) > 1:
        return _ask(q, found)
    entry = found[0] if found else None
    if entry is None and not re.fullmatch(r"[\w.+-]{2,60}", q):
        return _none(q)
    if entry is not None:
        program = _program(entry.exec).casefold()
        if is_harbor(entry.id) or program.startswith("harbor"):
            return "(I won't quit Harbor itself.)"
        if program in _SHELLS:
            return "(I won't quit the desktop's own shell.)"
    label = _text(entry.name if entry else q, 60)
    safe = _untouchable()

    def mine() -> list[_Proc]:
        return _procs_of(entry)

    def killable() -> list[_Proc]:
        return [p for p in mine() if not _is_protected(p, safe)]

    def open_windows() -> tuple[object, list[Window]]:
        # With no entry only a window that says it is this app counts.
        return _windows_of(entry, {p.pid for p in mine()}, q)

    backend, shown = open_windows()
    if entry is None and shown:
        label = _text(name_of(shown[0].app_id), 60) or label
    over_dbus = _ask_to_quit_over_dbus(entry)
    if over_dbus is None and not shown and not mine():
        return f"({label} isn't running.)" if entry else _none(q)

    def alive() -> bool:
        return bool(mine()) or bool(open_windows()[1])

    def still(how: str) -> str:
        return f"asked {label} to quit {how}, but it is still open (it may be asking about unsaved work)."

    if over_dbus:
        return (f"asked {label} to quit with its own quit command, and it closed." if _wait(alive) else still("with its own quit command"))
    if backend is not None and shown and "close" in backend.actions:
        asked = 0
        for window in shown:
            try:
                backend.act(window, "close")
                asked += 1
            except WindowError:
                continue
        if asked:
            if _wait(alive):
                return f"asked {label} to quit by closing its windows, and it closed."
            if not open_windows()[1]:
                return (f"asked {label} to quit by closing its windows. They closed, but the app "
                        "is still running in the background.")
            return still("by closing its windows")
    targets = killable()
    if not targets:
        return f"(I couldn't find a safe way to ask {label} to quit.)"
    for target in targets:
        _terminate(target)
    if _wait(alive):
        return (f"asked {label} to quit by ending its process, and it closed. Unsaved work may "
                "not have been offered for saving.")
    return still("by ending its process") + " Unsaved work may not have been offered for saving."


# -- list_running_apps ----------------------------------------------------------------------------------------------------

def name_of(app_id: str) -> str:
    """A display name for a window's app id: the desktop entry's, else the id's last part."""
    found = entries.find(app_id) if app_id else None
    if found is not None:
        return _text(found.name, 60)
    plain = app_id[:-len(".desktop")] if app_id.casefold().endswith(".desktop") else app_id
    return _text(_last(plain), 60) if app_id else ""


def _running_names() -> tuple[list[str], str] | None:
    """(sorted names, the front app's name or ""), or None when nothing can say."""
    try:
        listed = windows.backend().list()
    except (WindowError, OSError):
        listed = None
    if listed is not None:
        mine = [w for w in listed if not w.harbor and w.app_id]
        names = {name_of(w.app_id) for w in mine}
        front = next((name_of(w.app_id) for w in mine if w.focused), "")
        return sorted(names - {""}, key=str.casefold), front
    names = set()
    for p in _scan():
        found = entries.find(p.unit) if p.unit else None
        if found is not None and not found.no_display and not _is_protected(p, set()):
            names.add(_text(found.name, 60))
    return (sorted(names, key=str.casefold), "") if names else None


def list_running_apps() -> str:
    """"N apps open: A, B. Frontmost: A." where the front one is known."""
    found = _running_names()
    if found is None:
        return ("(I can't tell which apps are open: this desktop gives no list of windows and "
                "no app is running in its own control group.)")
    names, front = found
    if not names:
        return "Nothing is running."
    count = f"{len(names)} app{'s' if len(names) != 1 else ''} open"
    return f"{count}: {', '.join(names)}." + (f" Frontmost: {front}." if front else "")


# -- what the safety check and the window code ask -----------------------------------------------------------------

_RUNNER_NAMES = frozenset({
    "terminal", "console", "gnome-terminal", "ptyxis", "konsole", "kitty", "alacritty", "foot",
    "footclient", "xterm", "uxterm", "urxvt", "rxvt", "wezterm", "tilix", "terminator",
    "xfce4-terminal", "lxterminal", "qterminal", "mate-terminal", "cool-retro-term", "st",
    "terminology", "sakura", "guake", "tilda", "yakuake", "kgx", "blackbox", "ghostty", "contour",
    "cosmic-term", "bash", "sh", "zsh", "fish", "dash", "python", "python3", "node", "perl",
    "ruby", "flatpak", "systemctl", "systemd-run", "java", "javaw", "wine", "wine64", "mono",
    "dotnet", "appimagelauncher",
})


def _runs(entry: Entry) -> bool:
    words = entry.exec.split()
    program = (_program(entry.exec) or (os.path.basename(words[0]) if words else "")).casefold()
    return ("TerminalEmulator" in entry.categories or program in _RUNNER_NAMES
            or _last(entry.id).casefold() in _RUNNER_NAMES)


def runs_what_it_is_given(name: str) -> bool:
    """For a safety decision: this app runs the commands or scripts it is handed (a terminal,
    a shell). Local files only; never raises,
    and answers True when it cannot tell."""
    try:
        q = _fold(name)
        if not q:
            return False
        found = resolve(name, probe=False)
        if found:
            return any(_runs(e) for e in found)
        return os.path.basename(q) in _RUNNER_NAMES
    except Exception:  # noqa: BLE001 - it decides whether a card is shown: when unsure, ask
        return True


def _same_id(window: Window, wanted: str) -> bool:
    """The window's id is exactly the name given, with or without ".desktop"; never a part of it."""
    return bool(window.app_id) and bool(set(entries.forms(window.app_id)) & set(entries.forms(_fold(wanted))))


def window_matches(window: Window, wanted: str) -> bool:
    """The window belongs to the app the person named: the one installed app that name means,
    or, when no installed app does, a window whose id is exactly that name."""
    if not _fold(wanted) or not window.app_id:
        return False
    found = resolve(wanted, probe=False)
    if found:
        return len(found) == 1 and _window_is(window, found[0])
    return _same_id(window, wanted)


def windows_named(wanted: str, listed: list[Window], probe: bool = False) -> tuple[str, list[Window], str]:
    """(the app's name, its windows, "") for the app `wanted` means, or ("", [], a whole sentence)
    when it could mean more than one app. Harbor's own windows are never among them."""
    others = [w for w in listed if not w.harbor and w.app_id]
    found = resolve(wanted, probe=probe)
    if len(found) > 1:
        return "", [], _ask(wanted, found)
    if found:
        return _text(found[0].name, 60), [w for w in others if _window_is(w, found[0])], ""
    mine = [w for w in others if _same_id(w, wanted)]
    names = sorted({name_of(w.app_id) for w in mine})
    if len(names) > 1:
        return "", [], (f"(More than one app matches '{_text(wanted, 40)}': {', '.join(names[:5])}. "
                        "Which one do you mean?)")
    return (names[0] if names else _text(wanted, 60)), mine, ""


# -- which tools work here ------------------------------------------------------------------------------------------------

def available() -> dict[str, str]:
    """Why each of open_app, quit_app and list_running_apps cannot work here, or ""."""
    no_apps = ("Harbor found no installed apps on this computer: it reads the .desktop files in "
               "the usual application folders, and there are none.")
    no_desktop = "Harbor is not running inside a desktop session, so an app it opens would have no screen."
    opening = (no_desktop if not sessions.detect().graphical else "" if entries.shown() else no_apps)
    window_reason = windows.reason()
    scan = _scan()
    if not window_reason:
        listing = quitting = ""
    else:
        listing = ("" if any(p.unit for p in scan) else
                   "Harbor can't tell which apps are open: this desktop gives no list of windows, and "
                   "no app here runs in its own systemd group.")
        quitting = "" if scan else "Harbor can't see this computer's running programs, so it can't quit an app."
    return {"open_app": opening, "quit_app": quitting, "list_running_apps": listing}

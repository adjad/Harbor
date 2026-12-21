"""Linux-only safety policy tables and helpers: XDG folders, launchers, commands Harbor never runs.

Moved verbatim from service/safety/policy.py in 5C.2 (no behaviour change); policy.py re-exports every name here.
"""
from __future__ import annotations

import asyncio
import importlib
import os
import re
import stat
import threading
import time
import weakref
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import unquote
from service import hostplatform
from service.safety.policy_rules import (
    _ACTING_APPS,
    _ACTIVE_FILE,
    _GLOB_ANY,
    _GLOB_BRACE,
    _GLOB_BUDGET,
    _GLOB_WORD_CHARS,
    _HOME_SECRET_GLOBS,
    _HOME_WORD,
    _LINUX_SESSION_STARTUP,
    _PLAIN_SCHEMES,
    _SHELL_DOTGLOB,
    _SHELL_WORD_BREAK,
    _TOGGLE_OFF_CUTS,
    _TOGGLE_OFF_HARMLESS,
    _app_base_name,
    _brace_options,
    _glob_keeps_a_name,
    _glob_segment_matches,
    _glob_unbalanced,
    _linux_password_folders,
    _on_linux,
    _within,
)


def app_open_hit(args: dict) -> str | None:
    """Why an open_app call needs a card in every mode, or None: the same rule
    as shell `open`. Shortcuts or Terminal, a scheme other than http(s) or
    file (shortcuts://, imessage:, sms:, tel:, facetime:, mailto:...), or a
    file that runs or links somewhere when opened."""
    name = str(args.get("name") or "").strip()
    target = str(args.get("target") or "").strip()
    if _app_base_name(name) in _ACTING_APPS or (_on_linux() and _linux_runs_what_it_is_given(name)):
        return f"opens {name}, which runs what it is given"
    if (m := re.match(r"\s*([a-z][a-z0-9+.-]*):", target, re.IGNORECASE)) and len(m.group(1)) > 1:
        if m.group(1).lower() not in _PLAIN_SCHEMES:
            return f"opens a {m.group(1)}: link"
    if target and _ACTIVE_FILE.search(target):
        return "opens a file that runs or links somewhere"
    return _linux_app_open_hit(name, target) if _on_linux() else None


def toggle_off_hit(tool: str | None, args: dict | None) -> str | None:
    """What this toggle_setting call would cut off (for the card), or None."""
    if tool != "toggle_setting" or not isinstance(args, dict):
        return None
    if args.get("on") is True:
        return None
    from service.tools.system_extras import setting_key
    key = setting_key(str(args.get("setting", "")))
    if key in _TOGGLE_OFF_HARMLESS:
        return None
    if _on_linux() and key in _LINUX_TOGGLE_OFF_CUTS:
        return _LINUX_TOGGLE_OFF_CUTS[key]
    return _TOGGLE_OFF_CUTS.get(key, f"the {key or 'unnamed'} setting")


def _home_glob_hit(form: str, places: tuple[tuple[str, ...], ...]) -> str | None:
    """A wildcard path in home that the shell can expand to one of `places` (_HOME_SECRET_GLOBS,
    _HOME_CODE_RUN_GLOBS): `~/.s?h/id_rsa`, `$HOME/.{ssh,aws}`, `~/.zsh_hist*`,
    `~/Library/LaunchAg?nts/`. The literal patterns read names only as written.

    Narrow on purpose: only a path that starts at home (`~`, `$HOME`, /Users/<name>,
    /home/<name>), and every wildcard segment that matches must keep part of the name, so
    `~/.*`, `~/.config/*` and relative wildcards are left to the rules that read them already.
    shell_secret_hit skips it for a command that only lists (_only_lists), as it does the
    folder rule: `ls ~/.m*` reads names, not a key. Case does not matter, braces are expanded,
    `[...]` is any one character and `*`/`?` do not match a leading dot unless dotglob is on,
    as in _moe_glob_hit."""
    import posixpath
    if _on_linux():
        places += (_LINUX_HOME_SECRET_GLOBS if places is _HOME_SECRET_GLOBS
                   else _LINUX_HOME_CODE_RUN_GLOBS)
    dotglob = bool(_SHELL_DOTGLOB.search(form))
    budget = _GLOB_BUDGET
    for word in _SHELL_WORD_BREAK.split(form.casefold()):
        if not any(mark in word for mark in "*?[{}"):
            continue
        word = _glob_unbalanced(word)
        expanded = _brace_options(word, budget) if budget > 0 and len(word) <= _GLOB_WORD_CHARS else None
        if expanded is None:
            # Too big to expand: each brace group may be any text.
            for _ in range(8):
                word, found = _GLOB_BRACE.subn(_GLOB_ANY, word)
                if not found:
                    break
            options = [word]
        else:
            options, spent = expanded
            budget -= spent
        for option in options:
            for spelling in dict.fromkeys((option, posixpath.normpath(option))):
                if not (home := _HOME_WORD.match(spelling)):
                    continue
                parts = [part for part in spelling[home.end():].split("/")[:3] if part not in ("", ".")]
                keeps = [_glob_keeps_a_name(part) for part in parts]
                for place in places:
                    if len(parts) >= len(place) and all(
                            keep and _glob_segment_matches(name, part, dotglob)
                            for name, part, keep in zip(place, parts, keeps)):
                        return word.replace(_GLOB_ANY, "…")[:60]
    return None


def _unavailable_tool(tool: str | None) -> str:
    """Why this computer cannot run `tool` (a whole sentence), or "". Always "" on a Mac. The
    one place decide() asks, so a tool hidden from the model is refused when it is named
    anyway. Not knowing is a refusal."""
    if not tool or not _on_linux():
        return ""
    try:
        return hostplatform.mac_only_reason(tool)
    except Exception:  # noqa: BLE001 - cannot tell: refuse
        return "Harbor couldn't check whether this works on this computer, so it did nothing."


def _linux_base(var: str, default: str) -> list[Path]:
    """Both places an XDG folder can be: the default, and where `var` points when it is set
    (an absolute path, as the XDG rules require; anything else is ignored by programs too).
    Both, because the desktop's programs may not share this service's environment."""
    found = [Path.home() / default]
    value = os.environ.get(var) or ""
    if os.path.isabs(value):
        found.append(Path(value))
    return list(dict.fromkeys(found))


_LINUX_XDG_HOMES = (("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                    ("XDG_STATE_HOME", ".local/state"), ("XDG_CACHE_HOME", ".cache"))


def _linux_runtime_dirs() -> list[Path]:
    """/run/user/<uid> and $XDG_RUNTIME_DIR: the sockets of the keyring, the session bus and
    Harbor itself."""
    found = [Path(f"/run/user/{os.getuid()}")]
    value = os.environ.get("XDG_RUNTIME_DIR") or ""
    if os.path.isabs(value):
        found.append(Path(value))
    return list(dict.fromkeys(found))


def linux_harbor_dirs() -> list[Path]:
    """Harbor's own folders outside its data folder: settings, data, state (logs), cache, and
    the sockets and per-launch tokens in the runtime folder. [] on a Mac."""
    if not _on_linux():
        return []
    bases = [base for var, default in _LINUX_XDG_HOMES for base in _linux_base(var, default)]
    return list(dict.fromkeys(base / "harbor" for base in (*bases, *_linux_runtime_dirs())))


def _linux_also_moved(roots: list[Path]) -> list[Path]:
    """`roots`, and each one below ~/.config, ~/.local/share... also where the matching XDG
    variable puts it."""
    out = list(roots)
    for var, default in _LINUX_XDG_HOMES:
        usual, *moved = _linux_base(var, default)
        for base in moved:
            out += [base / root.relative_to(usual) for root in roots
                    if root != usual and root.is_relative_to(usual)]
    return list(dict.fromkeys(out))


_LINUX_KEYRINGS = (".local/share/keyrings", ".local/share/kwalletd", ".password-store")

# Beside the Linux stores _credential_roots already lists on every platform: whole snap and
# flatpak data folders (each app keeps its sign-ins there under a name of its own), more
# browsers, chat apps and password managers, mail stores, other tools' tokens, the cookie
# that lets a program draw on and read the X screen, and more shell histories.
_LINUX_SECRET_PLACES = (
    "snap", ".var/app", ".pki", ".cert", ".Xauthority", ".ICEauthority",
    ".config/vivaldi", ".config/opera", ".config/librewolf", ".librewolf", ".waterfox", ".zen",
    ".config/Signal", ".config/Bitwarden", ".config/1Password", ".config/keepassxc",
    ".config/KeePass", ".config/Slack", ".config/discord", ".config/Element",
    ".config/op", ".config/sops", ".config/age", ".config/rclone", ".config/containers",
    ".config/hub", ".config/glab-cli", ".config/goa-1.0", ".config/evolution", ".config/geary",
    ".local/share/evolution", ".local/share/geary", ".local/share/kmail2", ".local/share/akonadi",
    ".local/share/TelegramDesktop", ".local/share/gnome-online-accounts", ".local/share/kpeople",
    ".local/share/python_keyring", ".local/share/gopass", ".local/share/fish/fish_history",
    ".config/kwalletrc", ".python_history", ".node_repl_history", ".psql_history", ".mysql_history",
    ".pgpass", ".my.cnf", ".cargo/credentials", ".cargo/credentials.toml", ".terraform.d",
    ".config/doctl", ".azure", ".oci", ".fetchmailrc", ".msmtprc", ".mutt", ".muttrc",
    ".config/mutt", ".config/neomutt", ".config/msmtp", ".codex", ".gemini", ".cursor")

# Beside _LINUX_SESSION_STARTUP: the rest of what a desktop, a terminal or a file manager
# reads and then runs commands from.
_LINUX_RUN_PLACES = (
    ".config/systemd", ".local/share/systemd", ".local/share/dbus-1", ".config/plasma-workspace",
    ".config/wayfire.ini", ".config/wayfire", ".config/weston.ini", ".config/waybar", ".config/kanshi",
    ".config/swayidle", ".config/swaylock", ".config/mako", ".config/dunst", ".config/rofi",
    ".config/wofi", ".config/cosmic", ".config/miracle-wm", ".config/mango", ".config/dwl",
    ".sway", ".i3", ".config/openbox", ".config/awesome", ".config/bspwm", ".config/sxhkd",
    ".config/qtile", ".config/herbstluftwm", ".xbindkeysrc", ".xmonad", ".config/xmonad",
    ".config/kglobalshortcutsrc", ".config/khotkeysrc", ".config/kwinrc", ".config/kwinrulesrc",
    ".config/mimeapps.list", ".local/share/mime", ".config/dconf", ".config/xfce4", ".config/lxsession",
    ".config/lxqt", ".config/cinnamon-session", ".local/share/cinnamon", ".config/pipewire",
    ".config/wireplumber", ".pam_environment", ".config/user-dirs.dirs", ".config/user-tmpfiles.d",
    ".local/share/user-tmpfiles.d", ".local/share/kwin", ".local/share/kio", ".local/share/kservices5",
    ".local/share/kservices6", ".local/share/nautilus", ".local/share/nautilus-python",
    ".local/share/nemo", ".local/share/caja", ".local/share/file-manager", ".local/share/thunar",
    ".config/Thunar", ".config/zsh", ".zsh", ".oh-my-zsh", ".config/tmux", ".tmux.conf", ".screenrc",
    ".config/kitty", ".config/alacritty", ".config/foot", ".config/ghostty", ".config/wezterm",
    ".wezterm.lua", ".config/mpv", ".config/direnv", ".lesskey", ".config/lesskey", ".config/ranger",
    ".config/lf", ".config/yazi", ".config/containers/systemd", ".config/flatpak", ".bash_aliases",
    ".local/share/flatpak", ".cargo/config", ".cargo/config.toml", ".config/pip", ".pip",
    ".local/share/bash-completion", ".selected_editor", ".crontab")

# Arguments that name the thing acted on, not where it goes.
_LINUX_ACTED_ON_KEYS = frozenset({"path", "paths", "source", "src", "target", "file", "files"})


def _linux_credential_roots(roots: list[Path]) -> list[Path]:
    home = Path.home()
    return _linux_also_moved([*roots, *(home / name for name in _LINUX_SECRET_PLACES),
                              *linux_harbor_dirs(), *_linux_runtime_dirs()])


def _linux_path_dirs() -> list[Path]:
    """Folders a file placed in runs by its name: the ones on PATH inside home, and
    /usr/local, which policy.linux.yaml leaves writable."""
    home = Path.home()
    found = [Path("/usr/local"), Path("/var/usrlocal"), home / ".cargo" / "bin", home / "go" / "bin",
             home / ".local" / "bin", home / "bin"]
    for word in (os.environ.get("PATH") or "").split(os.pathsep):
        place = Path(word)
        if place.is_absolute() and place != home and place.is_relative_to(home):
            found.append(place)
    return list(dict.fromkeys(found))


def _linux_code_exec_roots(roots: list[Path]) -> list[Path]:
    home = Path.home()
    return _linux_also_moved([*roots, *(home / name for name in _LINUX_RUN_PLACES),
                              *linux_harbor_dirs(), *_linux_path_dirs()])


# The main home folders by the names the desktop gave them, often not in English.
_LINUX_USER_DIR = re.compile(
    r'\s*XDG_(?:DESKTOP|DOWNLOAD|DOCUMENTS|MUSIC|PICTURES|VIDEOS)_DIR="((?:[^"\\]|\\.)*)"\s*')


def _linux_named_folders() -> list[Path]:
    """The folders ~/.config/user-dirs.dirs names that are written as below home, unchecked.

    The file is shell text, read here as data and never run: a value is an absolute path or
    starts with $HOME/, and any other `$` or a backquote drops it."""
    home = Path.home()
    found = []
    for base in _linux_base("XDG_CONFIG_HOME", ".config"):
        for line in _linux_small_text(base / "user-dirs.dirs").splitlines():
            if not (m := _LINUX_USER_DIR.fullmatch(line)):
                continue
            raw = re.sub(r"\\(.)", r"\1", m.group(1).removeprefix("$HOME/"))
            if re.search(r"[$`\x00-\x1f]", raw) or (raw == m.group(1) and not raw.startswith("/")):
                continue
            folder = Path(os.path.normpath(home / raw))
            if folder != home and folder.is_relative_to(home):
                found.append(folder)
    return list(dict.fromkeys(found))


def _linux_small_text(path: Path, limit: int = 64_000) -> str:
    """A small ordinary text file, or "" when it is anything else (a pipe would hang a read)."""
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NONBLOCK), encoding="utf-8", errors="replace") as f:
            return f.read(limit) if stat.S_ISREG(os.fstat(f.fileno()).st_mode) else ""
    except (OSError, ValueError):
        return ""


# /proc/<process>/root is the whole disk again, and /proc/<process>/cwd, fd/N and /dev/fd/N are
# whatever that process has open: names that say nothing about what they reach.
_LINUX_PROC_ROOT = re.compile(r"^/proc/(?:self|thread-self|[0-9]+)(?:/task/[0-9]+)?/root(?=/|$)", re.IGNORECASE)


def _linux_plain_forms(path: str) -> set[str]:
    """Other spellings of an absolute path: repeated slashes and `/./` dropped (Python keeps a
    leading `//`, Linux reads it as `/`), and /proc/<process>/root taken off. Read from the
    text as well as resolved on disk, so the answer does not depend on that process still
    being there."""
    if not path.startswith("/"):
        return set()
    plain = re.sub(r"/(?:\.?/)+", "/", path)
    found = {plain}
    while (m := _LINUX_PROC_ROOT.match(plain)):
        plain = plain[m.end():] or "/"
        found.add(plain)
    return found


# Reading one of these asks: a process's open files, memory and environment (tokens are handed
# over there), raw disks, and the runtime folder's sockets and app mounts.
_LINUX_ODD_READS = re.compile(
    r"^/(?:proc/(?:self|thread-self|[0-9]+|kcore|keys|kmsg)(?:/|$)|dev/(?!(?:null|zero|full|u?random)$|shm/)"
    r"|run/(?:user|credentials|secrets)(?:/|$)|var/run/user(?:/|$))", re.IGNORECASE)

# Device files any program writes to.
_LINUX_PLAIN_DEVICE = re.compile(r"/dev/(?:null|zero|full|tty|stdin|stdout|stderr|fd/[0-9]+|pts/[0-9]+|shm/.+)")

# The system's own folders: the same places path_deny in policy.linux.yaml names, for what a
# command writes (tests/test_linux_policy.py holds the two together). The exemptions are
# matched in exact case. /run/media holds the person's own USB drives.
_LINUX_SYSTEM = re.compile(
    r"/(?:bin|sbin|etc|boot|efi|sys|srv|opt|nix|ostree|sysroot|snap|root|lib(?:32|64|x32)?"
    r"|run(?!(?-i:/media/[^/]+/[^/]+/))|usr(?!(?-i:/local)(?:/|$))"
    r"|var/(?:lib|db|cache|log|logs|spool|run|lock|opt|srv|mnt|backups|mail|www|crash|snap|roothome|local|games))"
    r"(?:/|$)", re.IGNORECASE)


def _linux_system_write(path: str | None) -> str | None:
    """What an absolute path is when no command may write, move or delete there, or None."""
    if not path or not path.startswith("/"):
        return None
    for spelled in _linux_plain_forms(path):
        if _within(spelled, ["/proc"]):
            return "a system folder that can stand for any other place"
        if _within(spelled, ["/dev"]) and not _LINUX_PLAIN_DEVICE.fullmatch(spelled):
            return "a disk or another device"
        if _LINUX_SYSTEM.match(spelled):
            return "a system folder"
    return None


_LINUX_ROOTS = frozenset({"/home", "/root", "/boot", "/efi", "/proc", "/sys", "/dev", "/run", "/srv",
                          "/mnt", "/media", "/snap", "/lib", "/lib32", "/lib64", "/nix", "/ostree",
                          "/sysroot", "/var/home", "/var/lib", "/run/media"})

_LINUX_HOME_NAMES = frozenset({"videos", "templates", "snap", ".local", ".var", ".mozilla",
                               ".thunderbird", ".password-store", ".pki"})

_LINUX_CRITICAL_PROCESSES = frozenset({
    "systemd", "dbus-daemon", "dbus-broker", "gnome-shell", "gnome-session", "gnome-session-binary",
    "plasmashell", "kwin", "kwin_wayland", "kwin_x11", "ksmserver", "xorg", "xwayland", "sway", "hyprland",
    "niri", "labwc", "river", "cosmic-comp", "cinnamon", "xfce4-session", "gdm", "gdm3", "sddm", "lightdm",
    "greetd", "networkmanager"})

# They keep the commands they read and run them later, in a shell.
_LINUX_LATER_SHELLS = frozenset({"at", "batch"})

# What a plain delete may be carded for outside home. Other disks are not here, so a recursive
# delete on one is refused, as any absolute recursive delete is.
_LINUX_PLAIN_ORDINARY = (("/tmp", 1), ("/var/tmp", 1), ("/usr/local", 2))


# Programs that start the command after them, and how many words of their own come first
# (`timeout 5 rm`, `flock FILE rm`). The options in between are not parsed: see
# _linux_command_starts. The Mac's own list (_nr_unwrap) reads the BSD forms of some of them.
_LINUX_WRAPPERS = {
    **dict.fromkeys((
        "env", "nice", "nohup", "time", "stdbuf", "busybox", "toybox", "xargs", "command", "exec",
        "builtin", "watch", "unbuffer", "chronic", "setsid", "ionice", "systemd-run", "flatpak-spawn",
        "host-spawn", "distrobox-host-exec", "unshare", "nsenter", "firejail", "fakeroot", "dbus-run-session",
        "dbus-launch", "systemd-inhibit", "systemd-cat", "prlimit", "numactl", "linux32", "linux64",
        "setpriv", "uclampset", "strace", "ltrace", "parallel", "sem", "xvfb-run", "cgexec", "choom",
        "eatmydata", "torsocks", "torify", "proxychains", "proxychains4", "runuser", "run0", "pkexec",
        "sudo", "doas", "gamemoderun", "prime-run", "ssh-agent", "sshpass", "expect", "coproc"), 0),
    **dict.fromkeys(("timeout", "chrt", "taskset", "flock", "chroot", "faketime", "setarch", "sg", "script",
                     "arch"), 1),
    **dict.fromkeys(("bwrap", "tmux", "screen"), 99)}

_LINUX_LOADER = re.compile(r"ld-(?:linux|musl)")            # /lib64/ld-linux-x86-64.so.2 /bin/rm ...


# An option whose value is itself a command (tar, rsync, sort, split, git, env).
_LINUX_RUN_OPTION = re.compile(
    r"--(?:split-string|checkpoint-action=exec|to-command|use-compress-program|compress-program|filter"
    r"|rsh|rsh-command|rsync-path|command|exec|eval|pager|info-script|new-volume-script)=(.*)"
    r"|[\w.-]+=!(.*)"                                        # git -c alias.x='!command'
    r"|-[a-zA-Z0]*S(.*\s.*)", re.DOTALL)                     # env -S'command', -vS'command'


_LINUX_AWKS = frozenset({"awk", "gawk", "mawk", "nawk", "original-awk"})

_LINUX_TRASHERS = frozenset({"trash", "trash-put", "gvfs-trash"})

_LINUX_FOLDER_COMMANDS = frozenset({"touch", "mkdir", "rmdir", "mkfifo", "mknod", "chattr", "setfacl"})


# Programs that write the file an option names: (its letters, its long names).
_LINUX_SAVES = {
    "curl": ("ocDK", ("--output", "--output-dir", "--cookie-jar", "--dump-header", "--trace", "--trace-ascii",
                      "--stderr", "--etag-save", "--libcurl", "--hsts", "--alt-svc")),
    "wget": ("OPoa", ("--output-document", "--directory-prefix", "--output-file", "--append-output",
                      "--save-cookies", "--warc-file")),
    "aria2c": ("dol", ("--dir", "--out", "--log")),
    "sort": ("o", ("--output",)), "shuf": ("o", ("--output",)), "tree": ("o", ()), "gcc": ("o", ()),
    "cc": ("o", ()), "unzip": ("d", ()), "7z": ("o", ())}


def _linux_option_values(args: list[str], letters: str, names: tuple[str, ...]) -> list[str]:
    """The values these options are given: `-o X`, `-oX`, `-sSo X`, `--output X`, `--outp=X`."""
    found = []
    for k, a in enumerate(args):
        after = args[k + 1:k + 2]
        if a == "--":
            break
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if len(name) > 3 and any(full.startswith(name) for full in names):
                found += [value] if eq else after
        elif a.startswith("-") and (m := re.search(f"[{letters}]", a[1:])):
            rest = a[1:][m.end():]
            found += [rest] if rest else after
    return found


def _linux_copy_into(args: list[str]) -> tuple[str, list[str]] | None:
    """(the folder, what goes into it) for GNU's `cp -t FOLDER FILE...`, where the last word is
    not the destination, or None."""
    into, rest, k = None, [], 0
    while k < len(args):
        a = args[k]
        k += 1
        if a == "--":
            rest += args[k:]
            break
        if a.startswith("--") and "=" not in a and len(a) > 3 and "--target-directory".startswith(a):
            into = args[k] if k < len(args) else ""
            k += 1
        elif a.startswith("--") and len(a.split("=", 1)[0]) > 3 and "--target-directory".startswith(
                a.split("=", 1)[0]) and "=" in a:
            into = a.split("=", 1)[1]
        elif (m := re.fullmatch(r"-([a-zA-Z]*?)t(.*)", a)) and not set(m.group(1)) & set("Sgmo"):
            into = m.group(2) or (args[k] if k < len(args) else "")
            k += 0 if m.group(2) else 1
        elif not a.startswith("-") or a == "-":
            rest.append(a)
    return None if into is None else (into, rest)


_LINUX_WRAPPER_WORDS = "|".join(sorted((re.escape(w) for w in _LINUX_WRAPPERS), key=len, reverse=True))

# A program by name, wherever it stands in the command: behind a wrapper, a path or quotes.
_LINUX_START = r"(?<![\w.-])"

_LINUX_END = r"(?![\w./-])"

# Where a command starts, wrappers included. For names that are also ordinary words.
_LINUX_CMD_POS = (r"(?:^|[;&|({\n`]|\$\(|\b(?:then|do|else)\b|(?<![\w.-])(?:" + _LINUX_WRAPPER_WORDS
                  + r")\b[^;&|\n]{0,200}?\s)\s*(?:[\w./~-]*/)?")

_LINUX_SHELL_EGRESS = [
    # Asks another program to act: the session bus, a portal, the window manager, a fake
    # keyboard or mouse, the clipboard, a service manager, a container or another namespace.
    _LINUX_START + r"(?:dbus-send|dbus-monitor|dbus-run-session|dbus-update-activation-environment|busctl|gdbus"
    r"|qdbus(?:6|-qt[56])?|kdeconnect-cli|xdg-open|xdg-email|kde-open[56]?|kioclient[56]?|gtk-launch|gnome-open"
    r"|exo-open|systemd-run|run0|flatpak-spawn|host-spawn|distrobox(?:-[a-z-]+)?|nsenter|unshare|bwrap|firejail"
    r"|chroot|machinectl|loginctl|xdotool|ydotool|wtype|wlrctl|wl-copy|wl-paste|xclip|xsel|swaymsg|i3-msg"
    r"|hyprctl|riverctl|gnome-session-quit|notify-send\.sh|docker|podman|nerdctl|buildah|lxc|incus|virsh|kubectl"
    r"|tmux|parallel|gdb|strace|fusermount3?|bindfs|sshfs|gocryptfs)" + _LINUX_END,
    _LINUX_CMD_POS + r"(?:toolbox|dex|screen|niri|handlr|dotool|mount|umount|udisksctl|ssh-add|mutt|neomutt|msmtp"
    r"|swaks|s-nail|xterm|foot|konsole|kitty|alacritty|wezterm|ghostty|gnome-terminal|ptyxis|kgx|expect)(?=\s|$)",
    r"\bgio\s+(?:open|launch|mount|set)\b", r"\b(?:flatpak|snap)\s+run\b",
    r"\bsystemctl\b[^;&|\n]*\s(?:start|stop|restart|try-\S+|reload\S*|kill|revert|clean|freeze|thaw)\b",
    # The network tools the list above already names, behind a wrapper it does not know.
    _LINUX_CMD_POS + r"(?:nc|ncat|netcat|socat|telnet|ssh|scp|sftp|ftp|tftp|ftpput|sendmail|mailx?)(?=\s|$|[;&|)`])",
    r"\bopenssl\s+s_client\b",
    r"/inet[46]?/(?:tcp|udp)/",                              # gawk's own sockets
    # Cuts the network or a device, or sends it another way.
    r"\bnmcli\b[^;&|\n]*\s(?:off|on|up|down|disconnect|connect|delete|modify|add|import|edit)\b",
    r"\brfkill\s+(?:block|toggle)\b",
    # Changes the whole computer: its clock, name, firewall, kernel settings or memory.
    r"\b(?:hostnamectl|timedatectl|localectl)\b[^;&|\n]*\sset-\w+", r"\bsysctl\b[^;&|\n]*(?:\s-\w*[wp]|=)",
    _LINUX_CMD_POS + r"date\b[^;&|\n]*\s(?:-s|--s)",
    _LINUX_START + r"(?:ip6?tables(?:-\w+)?|nft|ufw|firewall-cmd|swapoff|swapon|killall5|update-alternatives"
    r"|hwclock|setenforce|dmsetup|cryptsetup|losetup)" + _LINUX_END,
    _LINUX_CMD_POS + r"kill\b[^;&|\n]*\s1(?=\s|$|[;&|)`])",
    r"\bbluetoothctl\b[^;&|\n]*\s(?:off|disconnect|connect|remove|pair|trust)\b",
    # Loads code into, or changes the helper of, the program that follows.
    r"\b(?:LD_PRELOAD|LD_AUDIT|LD_LIBRARY_PATH|BASH_ENV|PROMPT_COMMAND|GIT_SSH(?:_COMMAND)?|GIT_PAGER|PAGER"
    r"|GIT_EXTERNAL_DIFF|MANPAGER|LESSOPEN|GIT_CONFIG_\w+)\s*=",
    r"\bgit\b[^;&|\n]*\s(?:-c|--config-env)[\s=]*[\"']?[\w.-]*(?:alias|pager|editor|sshcommand|hookspath|fsmonitor"
    r"|helper|textconv|external|command|cmd|program|driver|proxy)",
    # Ordinary programs with an option that runs a command.
    r"\btar\b[^;&|\n]*\s--?(?:checkpoint-action|to-command|use-compress-program|I\b|rsh-command|info-script)",
    r"\bsort\b[^;&|\n]*\s--compress-prog", r"\bsplit\b[^;&|\n]*\s--filter\b",
    r"\brsync\b[^;&|\n]*\s(?:-\w*e\b|--rsh\b|--rsync-path\b)",
    r"\b(?:less|more|man|vi|vim|nvim|view|ex|ed|emacs)\b[^;&|\n]*\s[\"']?(?:\+|-c\b|-P\b|--cmd\b|--pager|--eval|-[oO]\b)",
    r"\b[gmn]?awk\b[\s\S]*(?:\bsystem\s*\(|\|&?\s*[\"'\\]|[\"'\\]\s*\||\bprint\w*[^;}\n]*\|)",
    r"\bsed\b[^;&|\n]*(?:[\"'\s;{}/0-9$]e\s+[\w./~]|[/|,#]\w*e\w*[\"'](?:\s|$))",
]

_LINUX_SHELL_SECRET = [
    # /proc/<process>/... in any spelling, the fixed system facts aside.
    r"/proc(?:(?=$|[\s;&|)\"'])|/(?!(?:cpuinfo|meminfo|uptime|loadavg|version|swaps|filesystems|partitions"
    r"|diskstats)(?:$|[\s;&|)\"'])))",
    r"/dev/(?:fd(?![\w])|(?:nvme|mmcblk|vd|sd|hd|xvd|dm-|md|loop|sr|nbd|zram|pmem|mapper|disk|mem|kmem|port)[\w/]*)",
    r"/run/(?:user|credentials|secrets)\b", r"\$\{?XDG_(?:RUNTIME_DIR|(?:CONFIG|DATA|STATE|CACHE)_HOME)\b",
    _LINUX_START + r"(?:secret-tool|keyctl|kwallet-query|kwalletcli|kwalletmanager5?|keepassxc-cli|gopass|rbw"
    r"|pass-cli|lssecret|gnome-keyring(?:-daemon|-3)?|seahorse)" + _LINUX_END,
    r"\bkeyring\s+(?:-\S+\s+(?:[^-\s]\S*\s+)?)*(?:get|set|del|diagnose)\b", r"\bsecretstorage\b",
    r"\borg\.(?:freedesktop\.secrets?|gnome\.keyring|kde\.kwalletd?\d*)\b",
    _LINUX_CMD_POS + r"(?:pass|bw|op)(?=\s)",
    r"\bgpg2?\b[^;&|\n]*--(?:export-secret|delete-secret|export-ownertrust|edit-key)",
    r"\.(?:config|cache|local/(?:share|state))/harbor(?![\w-])",
    r"(?<![\w-])\.(?:Xauthority|pgpass|fetchmailrc|msmtprc|python_history|pki|codex|gemini|cursor)(?![\w-])",
    r"\.config/(?:vivaldi|opera|librewolf|Signal|Bitwarden|1Password|keepassxc|Slack|discord|Element|op|sops|age"
    r"|rclone|containers|goa-1\.0|evolution|geary)(?![\w-])",
    r"\.local/share/(?:evolution|geary|TelegramDesktop|gnome-online-accounts|akonadi|python_keyring)(?![\w-])",
    r"(?<![\w-])\.var(?:/app)?(?![\w-])",
]

_LINUX_SHELL_CODE_RUN = [
    r"\.config/(?:autostart(?:-scripts)?|systemd|environment\.d|plasma-workspace|sway|i3|hypr|niri|labwc|river"
    r"|wayfire|waybar|openbox|awesome|bspwm|sxhkd|qtile|cosmic|kglobalshortcutsrc|khotkeysrc|kwinrc"
    r"|mimeapps\.list|dconf|xfce4|lxsession|tmux|kitty|alacritty|foot|ghostty|wezterm|mpv|direnv|user-tmpfiles\.d"
    r"|zsh|containers/systemd)(?![\w-])",
    r"\.local/share/(?:applications|systemd|dbus-1|gnome-shell|plasma|kwin|kio|kservices[56]|nautilus(?:-python)?"
    r"|nemo|caja|cinnamon|file-manager|thunar|flatpak|user-tmpfiles\.d)(?![\w-])",
    r"(?<![\w.-])\.(?:xprofile|xinitrc|xsession|xsessionrc|pam_environment|tmux\.conf|screenrc|xbindkeysrc"
    r"|bash_aliases|lesskey|wezterm\.lua|oh-my-zsh)(?![\w-])",
    # Runs something later: timers, units, shortcuts, launchers, extensions.
    _LINUX_CMD_POS + r"(?:crontab|batch)(?=\s|$|[;&|)`])",
    _LINUX_CMD_POS + r"at\s+(?:-|\+|now\b|noon\b|midnight\b|teatime\b|today\b|tomorrow\b|[0-9])",
    r"\bsystemctl\b[^;&|\n]*\s(?:enable|reenable|link|edit|preset\S*|add-\S+|set-\S+|unset-\S+|import-environment"
    r"|daemon-\S+|bind|mount-image)\b",
    r"\bgsettings\s+(?:set|reset\S*)\b", r"\bdconf\s+(?:write|load|reset|update)\b",
    _LINUX_START + r"(?:kwriteconfig[56]?|desktop-file-install|xdg-desktop-menu|xdg-desktop-icon|xdg-autostart"
    r"|systemd-analyze)" + _LINUX_END,
    r"\bxdg-(?:mime\s+(?:default|install)|settings\s+set)\b", r"\bgnome-extensions\s+(?:install|enable|pack)\b",
    r"\bkpackagetool[56]?\b", r"\bflatpak\s+override\b",
]

# A program that only reads whatever its options say. Not `less` or `more`, which take commands
# to run, nor `file`, which can write its own database.
_LINUX_PLAIN_READS = frozenset({"cat", "ls", "head", "tail", "wc", "stat", "grep", "diff", "cmp", "md5sum",
                                "sha256sum"})

# On Linux these names are another program, or none, so whatever is called that is not known to
# start nothing; and `top` runs the commands its settings file names.
_NOT_LINUX_GRANTABLE = frozenset({
    "jot", "chflags", "ditto", "md5", "sw_vers", "vm_stat", "ioreg", "system_profiler", "pmset", "log",
    "mdfind", "mdls", "xattr", "plutil", "pbcopy", "pbpaste", "afplay", "top"})

# The rest of the home places as _home_glob_hit reads them: three names deep at most.
_LINUX_HOME_SECRET_GLOBS = tuple(tuple(place.casefold().split("/")) for place in (
    *(place for place in _LINUX_SECRET_PLACES if place.count("/") < 3),
    *(f"{base}/harbor" for _, base in _LINUX_XDG_HOMES)))

_LINUX_HOME_CODE_RUN_GLOBS = tuple(tuple(place.casefold().split("/")) for place in (
    *_LINUX_RUN_PLACES, *(place for place in _LINUX_SESSION_STARTUP if place.count("/") < 3)))


def _linux_names_a(form: str, roots: list[Path], *, as_argument: bool = False) -> str | None:
    """Which of `roots` a command's text spells out, from `/`, `~` or `$HOME`, or None. This is
    how a folder only the environment knows (a moved XDG folder) is recognized in text.
    `as_argument`: only after a space or a `>`, so running a program from it is not a hit."""
    text = re.sub(r"/(?:\.?/)+", "/", form).casefold()
    home = _nr_home().casefold()
    for root in roots:
        path = str(root).rstrip("/").casefold()
        if not path:
            continue
        spellings = [path]
        if path.startswith(home + "/"):
            spellings += [start + path[len(home):] for start in ("~", "$home", "${home}")]
        for spelled in spellings:
            # Found by plain search: as patterns these hundreds of names overflow re's cache
            # and are compiled again for every command.
            at = text.find(spelled)
            while at >= 0:
                end = at + len(spelled)
                if end == len(text) or not (text[end].isalnum() or text[end] in "_.-"):
                    start = at - 1 if at and text[at - 1] in "\"'" else at
                    if not as_argument or (start and (text[start - 1].isspace() or text[start - 1] in ">=")):
                        return spelled[:60]
                at = text.find(spelled, at + 1)
    return None


# What the folders that hold passwords have in them: a wildcard is judged by whether it can name one.
_LINUX_PASSWORD_FILES = {"harbor": ("secrets.v1", "keyring-used", "vault"),
                         "keyrings": ("login.keyring", "default", "user.keystore"),
                         "kwalletd": ("kdewallet.kwl", "kdewallet.salt")}


def _linux_glob_reaches_passwords(form: str) -> str | None:
    """A wildcard that the shell can expand to a folder of passwords or a file in it, also when
    no part of the folder's name is left: `cat ~/.local/share/*/secrets*`. From home, from
    each folder the command changes to, and wherever XDG_DATA_HOME points. One that could
    only name other files (`~/.local/share/*/a.txt`) is not a hit."""
    import posixpath
    if not any(mark in form for mark in "*?["):
        return None
    home, data = str(Path.home()).casefold(), str(_linux_password_folders()[0].parent).casefold()
    shares = list(dict.fromkeys((data, home + "/.local/share", str(Path(data).resolve()).casefold(),
                                 str(Path(home).resolve()).casefold() + "/.local/share")))
    text = form.casefold().replace("\\ ", " ")
    for name, value in (("${xdg_data_home}", data), ("$xdg_data_home", data), ("${home}", home), ("$home", home)):
        text = text.replace(name, value)
    words = [home + word[1:] if word == "~" or word.startswith("~/") else word
             for word in _SHELL_WORD_BREAK.split(text) if word]
    bases = [home, str(Path.cwd()).casefold()]
    for before, word in zip(words, words[1:]):
        if before in ("cd", "pushd") or before in ("-c", "--directory"):       # also `git -C`, `tar -C`
            bases += [posixpath.normpath(posixpath.join(base, word)) for base in bases[:8]]
    dotglob = bool(_SHELL_DOTGLOB.search(form))
    for word in words:
        if not any(mark in word for mark in "*?["):
            continue
        opened = _brace_options(_glob_unbalanced(word), _GLOB_BUDGET) if len(word) <= _GLOB_WORD_CHARS else None
        if opened is None:
            return word[:60]                      # too long to work out
        for option in opened[0]:
            # `--file=x*` and `a:b*` start a path after the sign as well.
            for start in dict.fromkeys((option, *re.split(r"[=:,]", option)[1:])):
                for base in dict.fromkeys(bases):
                    path = posixpath.normpath(posixpath.join(base, start))
                    if any(_linux_pattern_names(path, share, dotglob) for share in shares):
                        return word.replace(_GLOB_ANY, "…")[:60]
    return None


def _linux_pattern_names(path: str, share: str, dotglob: bool) -> bool:
    """Whether the wildcard `path` can name a password folder below `share`, or a file in one."""
    parts = path.strip("/").split("/")
    spread = [parts]
    if "**" in parts:                             # bash's globstar: any number of folders
        at = parts.index("**")
        spread = [parts[:at] + ["*"] * count + parts[at + 1:] for count in range(8)]
    above = share.strip("/").split("/")
    for pattern in spread:
        if len(pattern) <= len(above) or not all(
                _glob_segment_matches(name, part, dotglob) for name, part in zip(above, pattern)):
            continue
        folder, rest = pattern[len(above)], pattern[len(above) + 1:]
        for name, files in _LINUX_PASSWORD_FILES.items():
            if _glob_segment_matches(name, folder, dotglob) and (
                    not rest or any(_glob_segment_matches(each, rest[0], dotglob) for each in files)):
                return True
    return False


def _linux_after_cd(form: str) -> str:
    """Each relative word of a command written out from the folder a `cd` (pushd, `-C`) went to
    before it: `cd ~/.config && cp a autostart/b.desktop` names `~/.config/autostart/b.desktop`.
    Later `cd`s add to the folder; it is never taken back, so this errs toward asking."""
    import posixpath
    words = [word for word in _SHELL_WORD_BREAK.split(form) if word]
    folder, written = "", []
    for before, word in zip(["", *words], words):
        if before in ("cd", "pushd", "-C", "--directory"):
            folder = word if not folder or word.startswith(("/", "~", "$")) else posixpath.join(folder, word)
        elif folder and not word.startswith(("/", "~", "$", "-")):
            written.append(posixpath.normpath(posixpath.join(folder, word)))
    return " ".join(written)


# Terminals, beside _ACTING_APPS: by name, by desktop id, and as a person says them.
_LINUX_ACTING_APPS = frozenset({
    "gnome-terminal", "org.gnome.terminal", "ptyxis", "org.gnome.ptyxis", "app.devsuite.ptyxis", "kgx",
    "org.gnome.console", "console", "konsole", "org.kde.konsole", "yakuake", "org.kde.yakuake", "foot",
    "footclient", "org.codeberg.dnkl.foot", "xterm", "uxterm", "urxvt", "rxvt", "st", "xfce4-terminal",
    "tilix", "com.gexperts.tilix", "terminator", "terminology", "kitty", "alacritty", "wezterm", "wezterm-gui",
    "org.wezfurlong.wezterm", "ghostty", "com.mitchellh.ghostty", "cosmic-term", "com.system76.cosmicterm",
    "x-terminal-emulator", "xdg-terminal-exec", "terminal", "guake", "tilda", "sakura", "rio", "contour",
    "blackbox", "black box", "com.raggesilver.blackbox", "warp-terminal", "dev.warp.warp", "tabby"})

_LINUX_ACTIVE_FILE = re.compile(
    r"\.(?:desktop|sh|bash|zsh|fish|run|bin|appimage|deb|rpm|flatpak|flatpakref|flatpakrepo|snap|jar|jnlp|py|pyw"
    r"|pyc|pl|rb|exe|msi|bat|cmd|com|scr|pif|kdesktop|url|service)/?[\"']?\s*$", re.IGNORECASE)


def _linux_runs_what_it_is_given(name: str) -> bool:
    """Whether an app named to open_app is a terminal: on the list, called one, or said to be
    one by its own desktop entry. The entry can only add to the list, never take from it."""
    base = _app_base_name(name)
    if base in _LINUX_ACTING_APPS or re.search(r"terminal|konsole|ptyxis|[\w-]term$", base):
        return True
    try:
        apps = importlib.import_module("service.linux.desktop.apps")
        return bool(apps.runs_what_it_is_given(name))
    except Exception:  # noqa: BLE001 - not there, or it failed: the list is the answer
        return False


_LINUX_HEAD_BYTES = 4096

_LINUX_LAUNCHER_HEADINGS = (b"[desktop entry]", b"[kde desktop entry]", b"[internetshortcut]")


def _linux_launcher_heading(start: bytes) -> bool:
    """Whether a file's first line that says anything is a launcher's heading, in any case:
    blank lines and comments ("#" or ";") before it are skipped, as the desktop's readers skip
    them. Comments that fill all that was read count as a launcher: nothing says it isn't."""
    lines = start[:_LINUX_HEAD_BYTES].removeprefix(b"\xef\xbb\xbf").splitlines()
    for number, line in enumerate(lines):
        line = line.strip()
        if not line or line.startswith((b"#", b";")):
            continue
        if number == len(lines) - 1 and len(start) > _LINUX_HEAD_BYTES:
            return True                         # cut off: the heading may go on
        return line.lower().startswith(_LINUX_LAUNCHER_HEADINGS)
    return len(start) > _LINUX_HEAD_BYTES


def _linux_active_path(raw: str) -> str | None:
    """Why opening this file could run something, or None. Judged where it really points, by
    name and by its execute permission. A file Harbor cannot look at counts as one that runs."""
    unknown = "opens a file Harbor can't check, which may run when opened"
    runs = "opens a file that runs or links somewhere"
    if _LINUX_ACTIVE_FILE.search(raw):
        return runs
    seen = False
    try:
        path = Path(raw).expanduser()
        for place in (path,) if path.is_absolute() else (Path.home() / path, Path.cwd() / path):
            real = place.resolve()
            try:
                info = os.stat(real)
            except FileNotFoundError:
                continue
            seen = True
            if _LINUX_ACTIVE_FILE.search(real.name):
                return runs
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode):
                return unknown
            if info.st_mode & 0o111:
                return runs
            with open(real, "rb") as file:            # a launcher or a program by any name
                start = file.read(_LINUX_HEAD_BYTES + 1)
            if start.startswith((b"\x7fELF", b"MZ", b"#!")) or _linux_launcher_heading(start):
                return runs
    except (OSError, RuntimeError, ValueError):
        return unknown
    return None if seen else unknown


def _linux_app_open_hit(name: str, target: str) -> str | None:
    """app_open_hit's file check on Linux, once the app and the link scheme have passed."""
    for word in ([name] if "/" in name else []) + ([target] if target else []):
        if (m := re.match(r"([a-z][a-z0-9+.-]+):", word, re.IGNORECASE)):
            if m.group(1).lower() in ("http", "https"):
                continue
            rest = word[m.end():]
            if rest.startswith("//"):
                host, _, rest = rest[2:].partition("/")
                if host.lower() not in ("", "localhost"):
                    return "opens a file on another computer"
                rest = "/" + rest
            word = unquote(re.split(r"[?#]", rest, maxsplit=1)[0])
        if (hit := _linux_active_path(word)):
            return hit
    return None


# lock_or_sleep runs only for a person who asked for it in the request being answered:
# (action, whose request). service/safety/intent_guard.py notes it from that request's own
# words. A workflow, a check-in, a skill's steps or any other caller has noted nothing and is
# refused, and so is a call that has lost track of its request.
_LOCK_ASKED: ContextVar[tuple[str, object] | None] = ContextVar("harbor_policy_lock_asked", default=None)


def _this_request() -> object:
    """Who is asking: the running task, or the thread when there is none. Background work
    started during a turn copies the turn's context but is another task."""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    return weakref.ref(task) if task is not None else threading.get_ident()


def forget_lock_asked() -> None:
    """A turn ended (agent/loop.py): what its message asked for is not asked in the next."""
    _LOCK_ASKED.set(None)


def note_lock_asked(action: str | None) -> None:
    """Record that the person's own request asks for this lock_or_sleep action; None forgets
    it. Only service/safety/intent_guard.py calls this."""
    _LOCK_ASKED.set((action, _this_request()) if action in ("lock", "sleep") else None)


def _lock_not_asked(tool: str | None, args: dict | None) -> str:
    """Why this lock_or_sleep call is refused whatever the mode or grant, or ""."""
    if tool != "lock_or_sleep" or not _on_linux():
        return ""
    if _LOCK_ASKED.get() == (linux_lock_action(args if isinstance(args, dict) else {}), _this_request()):
        return ""
    return ("Harbor locks this computer or puts it to sleep only when you ask for it in that same "
            "message.")


_LINUX_TOGGLE_OFF_CUTS = {"voiceover": "the screen reader", "screen_reader": "the screen reader",
                          "airdrop": "file sharing"}

_LOWEST_UNASKED_BRIGHTNESS = 5


def linux_always_asks(tool: str | None, args: dict | None) -> str | None:
    """Why this call asks in every mode, whatever grant is stored, or None. Always None on a Mac.

    Sleep stops everything the person has running, an almost black screen hides the way back,
    and the clipboard often holds a password. Anything unclear counts as the case that asks."""
    if not _on_linux():
        return None
    args = args if isinstance(args, dict) else {}
    if tool == "clipboard_read":
        return "reads what you last copied, which can be a password — always confirmed"
    if tool == "lock_or_sleep":
        if linux_lock_action(args) == "lock":
            return None
        return "puts this computer to sleep, which stops what is running — always confirmed"
    if tool == "set_level":
        if args.get("setting") == "volume":
            return None
        percent = args.get("percent")
        if isinstance(percent, str) and re.fullmatch(r"\s*[0-9]{1,3}(?:\.[0-9]{1,6})?\s*%?\s*", percent):
            percent = float(percent.strip().rstrip("% "))
        if type(percent) in (int, float) and _LOWEST_UNASKED_BRIGHTNESS <= percent < float("inf"):
            return None
        return "can make the screen too dark to see — always confirmed"
    return None


def linux_lock_action(args: dict) -> str:
    """"lock" or "sleep": anything that is not plainly "lock" is treated as sleep."""
    return "lock" if args.get("action") == "lock" else "sleep"


# --- commands Harbor never runs -------------------------------------------------
# Owner decision (2026-11-10, review finding b09-safety#9): a recursive delete
# of an absolute path, and any other very dangerous command, is refused
# outright instead of getting a card. Checked in every mode, before full
# access, grants and the configurable floor, and not configurable: no card and
# no "Always allow". The person can still run the command in Terminal.
#
# Unlike _SHELL_DENY this does not match one regex against the raw string. It
# lifts out $(...), `...` and <(...) bodies (each checked on its own), splits
# the line into simple commands at ; && || | & ( ) and newlines with shell
# quoting applied, strips wrappers (VAR=1, env, sudo, doas, nohup, time, nice,
# command, exec, builtin, caffeinate, timeout, watch, xargs, busybox), and
# follows sh/bash/zsh -c, eval, su -c, env -S, osascript's `do shell script`
# and find -exec into the command they run. `cd` is followed, so
# `cd / && rm -rf usr` is a delete of /usr.
#
# What stays a card (the 2026-08-16 design still holds for these): a recursive
# delete of a plain relative path below an ordinary folder of the working
# folder (run_shell runs in home: `rm -rf build`, `rm -rf proj/build`,
# `rm -rf build/*`, `rm -rf *.egg-info`), the same after `cd` into a folder
# below home, into an ordinary folder elsewhere (/tmp) or into one only known
# at run time (`cd "$PROJECT"`), `find . -name X -delete`, `find build ...
# -delete`, and a find with a name, age or size filter under an ordinary
# folder (`find ~/Projects -name .DS_Store -delete`). A relative path that is
# one of home's main folders (Documents, Desktop, Library, .ssh, .moe ...) or
# directly inside one is refused like its absolute spelling, and so is one
# that resolves to a top or system folder (`cd / && rm -rf usr`). Heredoc
# bodies are text unless a shell or interpreter reads its program from them.
#
# It is still a reader of text: a name or path assembled by other means
# (printf escapes, a script file written first and run second, an
# interpreter's own rmtree) gets past it, and then gets the ordinary card.
NEVER_RUN_TAIL = "If you want it done, you can run it yourself in Terminal."


def _never_run_tail() -> str:
    return ("If you want it done, you can run it yourself in a terminal." if _on_linux()
            else NEVER_RUN_TAIL)


_NR_SUBST = "$_w{}_"

_NR_SUBST_RE = re.compile(r"\$_w(\d+)_")

_NR_FIND_END = "__harbor_find_end__"

_NR_DEPTH = 8

_NR_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "mksh"})

_NR_INTERPRETERS = _NR_SHELLS | frozenset({"perl", "ruby", "node", "php", "osascript", "lua"})

# Something that fetches from the network, or decodes hidden text.
_NR_FETCH = re.compile(
    r"(?<![\w.-])(?:curl|wget|fetch|aria2c|lwp-request)(?![\w.-])"
    r"|(?<![\w.-])base64\s+(?:-\w+\s+)*?(?:-d|-D|--decode)(?![\w-])"
    r"|(?<![\w.-])xxd\s+(?:-\w+\s+)*?-r(?![\w-])|(?<![\w.-])uudecode(?![\w.-])"
    r"|(?<![\w.-])openssl\s+(?:base64|enc)\b[^|;&]*\s-d(?![\w-])", re.IGNORECASE)

_NR_HOME_NAMES = frozenset({"desktop", "documents", "downloads", "library", "movies", "music",
                            "pictures", "public", "applications", "sites", ".ssh", ".moe",
                            ".gnupg", ".aws", ".config", ".trash"})

_NR_ROOTS = frozenset({"/", "/users", "/system", "/library", "/usr", "/etc", "/private",
                       "/private/etc", "/var", "/private/var", "/bin", "/sbin", "/applications",
                       "/opt", "/volumes", "/cores"})

_NR_CRITICAL_PROCESSES = frozenset({"loginwindow", "windowserver", "launchd", "kernel_task"})

_NR_READERS = frozenset({"cat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "ls",
                         "stat", "wc", "file", "diff", "cmp", "md5", "shasum", "echo"})

# destroyRAID is the older name of `appleRAID delete`; `ap` is short for `apfs`.
_NR_DISKUTIL = frozenset({"erasedisk", "erasevolume", "reformat", "partitiondisk", "zerodisk",
                          "randomdisk", "secureerase", "erasecd", "erasedvd", "destroyraid"})

_NR_DISKUTIL_GROUPS = frozenset({"apfs", "ap", "cs", "corestorage", "ar", "appleraid"})

_NR_DISKUTIL_SUB = frozenset({"deletecontainer", "deletevolume", "erasevolume", "delete",
                              "deletelvg", "deletelv"})

_NR_TMUTIL = frozenset({"delete", "disable", "disablelocal", "deletelocalsnapshots",
                        "thinlocalsnapshots", "removedestination", "deleteinprogress"})

_NR_GNU = frozenset({"rm", "find", "chmod", "chown", "chgrp", "dd", "truncate", "shred", "mv",
                     "cp", "tee", "kill"})

# Top-level folder names (users, system, library, usr ...), refused as a
# relative delete when the working folder is only known at run time.
_NR_TOP_NAMES = frozenset(p.rsplit("/", 1)[-1] for p in _NR_ROOTS if p != "/")

# macOS's own folders: a relative delete after `cd` into one is refused.
_NR_SYSTEM = ("/system", "/bin", "/sbin", "/usr", "/etc", "/private/etc", "/private/var/db",
              "/library/launchdaemons", "/library/launchagents", "/library/keychains")

# Every regex in this section is linear: no quantified group whose body can
# match the same text two ways, so a 16,000-character line cannot stall the
# event loop. _NR_BUDGET is the backstop: a check that has used this much
# CPU time is abandoned and the command refused (see never_run_hit).
_NR_BUDGET = 0.25

# A function that runs itself in the background or into a pipe: `:(){ :|:& };:`.
# The lookbehind starts the name only at a word's first character.
_NR_FUNC = re.compile(r"(?<![^\s(){}|&;<>'\"])([^\s(){}|&;<>'\"]+)[ \t]*\([ \t]*\)\s*\{([^{}]*)\}")

_NR_FORK_CODE = re.compile(r"fork\s+while\s+fork|while\s*(?:\(\s*)?(?:1|true|True)\s*(?:\)\s*)?"
                           r"(?::\s*)?(?:\{\s*)?(?:os\.|posix\.|Process\.)?fork\b")

_NR_BRACES = re.compile(r"\{[^{}]*\}")

_NR_BRACE_LIST = re.compile(r"\{([^{},]*,[^{}]*)\}")

_NR_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|(\\?)([^\s;&|<>()'\"]+))")

_NR_HEREDOC_MARK = "__harbor_heredoc_{}__"

_NR_HEREDOC_MARK_RE = re.compile(r"__harbor_heredoc_(\d+)__")

_NR_HEREDOC_BODY = "__harbor_hdb_{}__"

_NR_HEREDOC_BODY_RE = re.compile(r"__harbor_hdb_([0-9a-f]*)__")

# An interpreter one-liner that runs a command: its string literals are judged.
_NR_EXEC_HINT = re.compile(r"system|popen|subprocess|exec|spawn|`|%x|shell_exec|passthru"
                           r"|check_output|check_call|\brun\s*\(|\bcall\s*\(")

_NR_LITERAL = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"|`((?:[^`\\]|\\.)*)`")

_FORK_BOMB = "starts programs without end until the Mac stops responding"

_FETCHED_CODE = "runs code downloaded from the internet or decoded from hidden text"

_DISK_ERASE = "erases or repartitions a disk"

_SUDOERS = "edits the administrator rules"

_TOO_DEEP = "nests commands inside commands too deeply for Harbor to check"

_TOO_SLOW = "is too complicated for Harbor to check"

_REMOVES_USER = "deletes a user account"


class _NrTooSlow(Exception):
    """The never-run check used up _NR_BUDGET."""


class _NrContext:
    """Where a command line is when a simple command runs."""
    __slots__ = ("cwd", "fed", "depth", "inner", "deadline", "parens", "unknown", "shadowed")

    def __init__(self, cwd, depth=0, inner=None, deadline=None, unknown=None):
        # ("rel", path below home) or ("abs", path outside home), or None when
        # the folder is only known while the command runs.
        self.cwd = cwd
        self.fed = False          # operands also arrive on stdin (xargs)
        self.depth = depth
        self.inner = inner if inner is not None else []
        self.deadline = deadline if deadline is not None else time.thread_time() + _NR_BUDGET
        # The text being judged had an escaped or quoted parenthesis. They
        # reach a find expression as plain words and its grouping is not
        # worked out, so only the cautious filter rule applies.
        self.parens = False
        # Shared by every child: set when a shell's program text holds a
        # command's output somewhere other than its command word (see
        # _nr_resolve_program). The call then gets a card, not a refusal.
        self.unknown = unknown if unknown is not None else []
        # The line defines a function or alias named like a command whose
        # output is otherwise known (`echo(){ ...; }`), or switches a builtin
        # off: no output is known then (see _nr_shell_program).
        self.shadowed = False

    def child(self) -> "_NrContext":
        kid = _NrContext(self.cwd, self.depth + 1, self.inner, self.deadline, self.unknown)
        kid.parens = self.parens
        kid.shadowed = self.shadowed
        return kid

    def tick(self) -> None:
        if time.thread_time() > self.deadline:
            raise _NrTooSlow


def _nr_home() -> str:
    return str(Path.home()).rstrip("/") or "/"

"""Tiers, decisions, and the macOS shell, path, MCP and save-bundle rule tables of the safety policy.

Moved verbatim from service/safety/policy.py in 5C.2 (no behaviour change); policy.py re-exports every name here.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shlex
import threading
import unicodedata
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import unquote
from service import hostplatform


def _on_linux() -> bool:
    """Every Linux rule below is behind this, asked at each call so a test can set the flag."""
    return hostplatform.IS_LINUX


def _exact(text: str) -> str:
    """`text` for a comparison that LOOSENS something: a match skips a card, lifts a refusal
    or finds an exemption. A Mac's disk ignores letter case; on Linux /home/a/Work and
    /home/a/work are two folders, so there the case counts. Comparisons that only refuse or
    ask keep casefold(): matching too much is safe."""
    return text if _on_linux() else text.casefold()


def _computer() -> str:
    return "computer" if _on_linux() else "Mac"


class Tier(str, Enum):
    ALLOW = "allow"      # safe / read-only -> run automatically
    CONFIRM = "confirm"  # mutating / outbound -> ask the user first
    DENY = "deny"        # dangerous / irreversible -> refuse outright


@dataclass
class Decision:
    tier: Tier
    reason: str
    # Present only for implicit read-only shell admission. The executor must
    # run these validated arguments directly, never reinterpret the input.
    shell_argv: tuple[str, ...] | None = None
    # Present only for a plain delete's card (plain_delete_targets): the
    # (path, resolved path) pairs it was judged on, compared again by
    # run_shell immediately before the delete runs.
    delete_targets: tuple[tuple[str, str], ...] | None = None


# Implicit permission is deliberately limited to simple system utilities.
# Programs with interpreters, plugins, config hooks, pagers, setters, or output
# files (including git/find/rg/env/date) need the normal explicit authority.
# Fixed OS paths avoid PATH lookup, aliases, or a similarly named local script.
_READ_ONLY_SHELL_PROGRAMS = {
    "pwd": "/bin/pwd", "echo": "/bin/echo", "whoami": "/usr/bin/whoami",
    "uname": "/usr/bin/uname", "ls": "/bin/ls", "cat": "/bin/cat",
    "head": "/usr/bin/head", "tail": "/usr/bin/tail", "wc": "/usr/bin/wc",
}

_READ_ONLY_SHELL_FLAGS = {
    "pwd": "LP", "uname": "amnprsv", "ls": "aAhl1dF",
    "cat": "benstuv", "wc": "clmw",
}


def _read_only_shell_path(arg: str) -> str | None:
    """Anchor and validate one implicitly readable filesystem operand."""
    operand = Path(arg)
    if ".." in operand.parts:
        return None

    try:
        lexical_home = Path.home()
        home = lexical_home.resolve()
        anchored = operand if operand.is_absolute() else lexical_home / operand
        resolved = anchored.resolve()
        lexical_relative = anchored.relative_to(lexical_home)
        resolved_relative = resolved.relative_to(home)
    except (OSError, RuntimeError, ValueError):
        return None

    # Hidden paths and macOS's Library contain credentials, app databases, and
    # other private state that must require explicit shell authority. Check the
    # spelling supplied by the caller and the canonical target so a visible
    # symlink cannot bypass the boundary.
    for relative in (lexical_relative, resolved_relative):
        if any(part.startswith(".") for part in relative.parts):
            return None
        if relative.parts and relative.parts[0].casefold() == "library":
            return None
    return str(anchored)


# Shell or AppleScript text longer than this is not parsed or pattern-matched
# at all (shlex and the patterns below are slow on huge input): it is treated
# as needing a card, and a card cannot show it (CARD_TEXT_LIMIT), so it is
# refused. No real command is this long.
SHELL_TEXT_LIMIT = 16_000

# The most a confirmation card shows of a command or script. A longer one is
# refused rather than approved with a tail the user never saw.
CARD_TEXT_LIMIT = 4_000


# The broad recursive-delete entry. plain_delete_paths() names the one command
# shape it is skipped for.
_SHELL_BROAD_RM = r"\brm\s+-rf?\s+/"

# shell commands that are never allowed
_SHELL_DENY = [
    r"\brm\s+(-[a-zA-Z]*\s+)*(-rf|-fr|-r\s+-f|-f\s+-r)\b.*\s+(/|~|\$HOME)\s*$",
    _SHELL_BROAD_RM,
    r"\bsudo\b", r"\bsu\b\s", r"\bdoas\b",
    r"\bmkfs\b", r"\bdd\b\s+if=", r"\bfdisk\b", r"\bdiskutil\s+(quiet\s+)?(erase|reformat)",
    r"curl[^|]*\|\s*(sudo\s+)?(sh|bash|zsh)", r"wget[^|]*\|\s*(sh|bash|zsh)",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;",        # fork bomb
    r">\s*/dev/(disk|sd|rdisk)", r"\bchmod\s+-R\s+777\s+/",
    r"\bkillall\b", r"\bshutdown\b", r"\breboot\b", r"\bhalt\b",
    r"\blaunchctl\s+(unload|remove|bootout)",
    r"\bdefaults\s+delete\b", r"\bnvram\b",
]

# Harbor's own human-only send endpoints. POST /assistant/email_reply/* and
# /assistant/send_message_draft treat the request as the user's tap on Send
# (see email_reply_api.py), so the agent must never reach them from run_shell
# or run_applescript (`do shell script "curl …"`). Checked unconditionally —
# not configurable, and not lifted by full_access or disable_safety_floor —
# because no legitimate shell command calls them.
_LOCAL_SEND_DENY = [
    r"assistant/+(email_reply|send_message_draft)\b",
    r"assistant/+proactive/+cards/+[^/\s'\"]+/+fire\b",
    r"assistant/+needs_you/+[^/\s'\"]+/+(?:done|clear)\b",
    r"assistant/+proactive/+(?:todos|threads)/+[^/\s'\"]+/+(?:done|clear)\b",
    # /resetharbor's erase: only the app, after the person's Reset Harbor click.
    r"assistant/+reset_harbor\b",
    # Bounded: unbounded lazy runs here were quadratic on a long command.
    # The route patterns above already match the path at any length.
    r"(127\.0\.0\.1|localhost|\[::1\]|0\.0\.0\.0)[^\s'\"]{0,256}?:8765\b[^\s'\"]{0,256}?(email_reply|send_message_draft)",
]

# Harbor's own service port on a loopback host. A route built at run time
# (`u=email_reply; curl …/assistant/$u/send`) never shows in the text, but the
# command usually still names the port, so shell/AppleScript text aimed at it
# is refused, read routes included.
#
# This is a best-effort tripwire, not a boundary. It reads text, and a shell
# can build any host or port at run time (`p=$((8000+765))`, a hostname that
# resolves to 127.0.0.1, a script file written first and run second), so it
# will never be complete and is not meant to be. The cheap spellings are
# covered: leading zeros on the port, `/dev/tcp/<host>/<port>`, `/` or `:`
# before the host, and dotted hex/octal forms of 127.0.0.1. A command that
# names a loopback host or this port at all is also confirmed under full
# access (see _SHELL_EGRESS), so a missed spelling still gets a card. The real
# boundary is the per-launch app key every route of an app-launched backend
# requires (service/local_http.AppKeyGuard); a command never holds it.
_LOOPBACK_V4 = r"(?:127|0+177|0x0*7f)(?:\.(?:0x[0-9a-f]+|\d+)){1,3}"

_LOOPBACK_NAME = (r"(?:[\w.-]*localhost\.?|" + _LOOPBACK_V4 + r"|0+(?:\.0+){1,3}"
                  r"|\[[0-9a-z:.%]*\])")     # any bracketed IPv6 literal, zone ids included

_LOOPBACK_NUMBER = r"(?:0+|0x0+|2130706433|0x0*7f[0-9a-f]{6}|0+17700000001)"

_PORT = r"0*8765(?!\d)"

_LOCAL_SERVICE_DENY = [
    # host:8765, `nc host 8765`, ("host", 8765), "host:" & "8765", /dev/tcp/host/8765
    r"(?<![\w.-])" + _LOOPBACK_NAME + r"[:\s,&+/]+" + _PORT,
    # a bare-number host only with its colon or slash (`seq 0 8765` is not a URL)
    r"(?<![\w.-])" + _LOOPBACK_NUMBER + r"[:/]" + _PORT,
    # curl --resolve name:8765:127.0.0.1 and --connect-to ::127.0.0.1:8765
    r"(?<![\w.])0*8765:(?:" + _LOOPBACK_NAME + "|" + _LOOPBACK_NUMBER + r")(?![\w.])",
]


def _command_forms(text: str) -> tuple[str, ...]:
    """What the deny patterns read: the text percent-decoded until stable
    (uvicorn decodes the path, so `/assistant/%65mail_reply/send` reaches
    email_reply) and lowercased, and that again with shell quoting removed
    (`local''host:87\\65` is localhost:8765 to the shell)."""
    out = str(text)
    for _ in range(10):
        decoded = unquote(out)
        if decoded == out:
            break
        out = decoded
    out = out.lower()
    bare = re.sub(r"[\"'\\`]", "", out)
    return (out, bare) if bare != out else (out,)


def local_send_endpoint_hit(text: str) -> str | None:
    """The pattern a shell/AppleScript text matches if it would call a human-only send route."""
    return next((hit for form in _command_forms(text) if (hit := _any(_LOCAL_SEND_DENY, form))), None)


def local_service_hit(text: str) -> str | None:
    """The pattern a shell/AppleScript text matches if it names Harbor's own service port."""
    return next((hit for form in _command_forms(text) if (hit := _any(_LOCAL_SERVICE_DENY, form))), None)


def shell_text(args: dict) -> str:
    """Everything a shell-category call will run: run_shell's `cmd` and
    run_applescript's `script` (whose `do shell script` is a shell too)."""
    return " ".join(str(args.get(k) or "") for k in ("cmd", "script")).strip()


def _quote_forms(text: str) -> tuple[str, ...]:
    """The text, and the text with shell quoting removed (`~/.s"sh"` is ~/.ssh)."""
    bare = re.sub(r"[\"'\\]", "", text)
    return (text, bare) if bare != text else (text,)


_DO_SHELL_SCRIPT = re.compile(r'do\s+shell\s+script\s+"((?:[^"\\]|\\.)*)"', re.IGNORECASE)


def shell_forms(args: dict) -> tuple[str, ...]:
    """Every spelling of a shell-category call the floor and the checks judge:
    the text, its quote-stripped form, and for AppleScript each
    `do shell script "…"` body as the shell will see it."""
    text = shell_text(args)
    forms = list(_quote_forms(text))
    for body in _DO_SHELL_SCRIPT.findall(str(args.get("script") or "")):
        forms.extend(_quote_forms(re.sub(r"\\(.)", r"\1", body)))
    return tuple(dict.fromkeys(forms))


# A plain grep over files. With no shell operators or expansions it can only
# read and print, so searching docs that mention localhost:8765 (or a send
# route) is not a way to reach the service. Fixed program names only; ripgrep
# is left out because `rg --pre` runs a command.
_PLAIN_SEARCH_PROGRAMS = {"grep", "egrep", "fgrep"}


# Shell text that sends something off this Mac, or drives another app that can.
# Under full access these still get a card (see _decide); a standing grant
# cannot lift them. Like the deny above this reads text, so it is a net for the
# common shapes, not a guarantee: a script file, an alias or a name built at
# run time gets past it. run_applescript itself is always confirmed.
#
# Matched case-insensitively (macOS paths are case-insensitive, so CURL runs
# curl) against the text and its quote-stripped form.
_CMD_POS = (r"(?:^|[;&|({\n`]|\$\(|\b(?:then|do|else|exec|env|command|nohup|time|xargs|nice)\b)"
            r"\s*(?:-\S+\s+)*(?:[\w./~-]*/)?")

# A loopback host named anywhere: Harbor, oMLX and every other local service.
_LOOPBACK_ANYWHERE = [
    r"(?<![\w.-])(?:[\w.-]*localhost|" + _LOOPBACK_V4 + r"|0+(?:\.0+){3}|\[[0-9a-z:.%]*\])(?![\w-])",
    r"(?<![\w.-])" + _LOOPBACK_NUMBER + r"[:/]\d",
]

_SHELL_EGRESS = [
    # Apple Events: Mail, Messages and any other app, from the shell.
    r"(?<![\w.-])(?:osascript|osacompile|automator)(?![\w.-])",
    _CMD_POS + r"shortcuts\s+run\b",
    # Raw sockets, remote shells, file transfer, mail. Only where a command
    # starts, so ~/Library/Mail or ~/.ssh in a path is not a hit.
    _CMD_POS + r"(?:nc|ncat|netcat|socat|telnet|ssh|scp|sftp|ftp|tftp|sendmail|mailx?)(?=\s|$|[;&|)`])",
    r"/dev/(?:tcp|udp)/",
    # Protocols that write: mail submission, raw TCP through curl.
    r"\b(?:smtps?|gopher|dict|telnet|mqtts?)://",
    # wget uploads.
    r"(?<![\w.-])wget(?![\w.-])[\s\S]*(?:--(?:post-data|post-file|method|body-data|body-file|execute)\b|\s-e\s)",
    *_LOOPBACK_ANYWHERE,
    # Script interpreters that open sockets, send Apple Events or start other programs.
    r"(?<![\w.-])(?:python[\d.]*|node|ruby|perl|php|swift|deno|bun|lua|tclsh)(?![\w-])[\s\S]*"
    r"(?:socket|urllib|requests|httpx|aiohttp|http\.client|http\.server|smtplib|ftplib|telnetlib|xmlrpc"
    r"|fetch\s*\(|xmlhttprequest|net::|net/http|lwp|nsapplescript|scriptingbridge|sbapplication"
    r"|appscript|osascript|urlsession|subprocess|os\.system|child_process|`|(?<!\d)0*8765(?!\d)"
    r"|require\s*\(\s*[\"'`]?(?:node:)?(?:https?2?|net|tls|dgram)\b|\bnode:(?:https?2?|net|tls|dgram)\b"
    r"|open-uri|open_uri|uri\.open|\bopenuri\b)",
    # Uploads and pushes with tools that are otherwise ordinary.
    _CMD_POS + r"rsync\b[^;&|\n]*(?:\s[\w.@-]+:|rsync://)",
    r"\bgit\b[^;&|\n]*\spush\b",
    r"\bgh\s+(?:gist\s+create|(?:issue|pr)\s+(?:create|comment|edit)|release\s+(?:create|upload)"
    r"|api\b[^;&|\n]*\s(?:-f|-F|--field|--raw-field|--input|-X|--method)\b)",
    r"\baws\s+s3\s+(?:cp|mv|sync)\b", r"\baws\s+s3api\s+put-", r"\bgsutil\b[^;&|\n]*\s(?:cp|mv|rsync)\b",
    r"\brclone\s+(?:copy|copyto|move|moveto|sync)\b",
    # Anything piped into a shell or interpreter runs text the command fetched or built.
    r"\|\s*(?:sudo\s+)?(?:[\w./~-]*/)?(?:sh|bash|zsh|dash|ksh|fish|python[\d.]*|node|ruby|perl|osascript)(?![\w.-])",
]

# curl/wget are ordinary for reading a page. They need a card when they upload
# (data, form, file or a method other than GET/HEAD), read their flags from a
# file, mention Harbor's port, or splice command output into the request.
# Flags are case-sensitive (-d uploads, -D dumps headers), so these run on the
# text as written, quote-stripped.
_HTTP_CLIENT = re.compile(r"(?<![\w.-])(?:curl|wget)(?![\w.-])", re.IGNORECASE)

_CURL_UPLOAD = re.compile(
    r"(?:^|\s)-[a-zA-Z]*[dFTK]"                                  # -d, -F, -T, -K, clustered too
    r"|(?:^|\s)-[a-zA-Z]*X\s*(?!(?:GET|HEAD)\b)\S"                # -X POST, -XPUT
    r"|(?:^|\s)--(?:data[\w-]*|form[\w-]*|json|upload-file|request|config|mail-rcpt|mail-from)\b"
    r"|\$\(|`|(?<!\d)0*8765(?!\d)")


# `open` hands a URL to whatever app owns its scheme. Web pages and files are
# ordinary; every other scheme (shortcuts://, imessage:, sms:, tel:,
# facetime:, mailto:...) can start a call, a message or a Shortcut, so it asks.
_OPEN_COMMAND = re.compile(_CMD_POS + r"open(?![\w.-])([^;&|\n]*)", re.IGNORECASE)

_URL_SCHEME = re.compile(r"(?:^|[\s\"'=])([a-z][a-z0-9+.-]*):", re.IGNORECASE)

_PLAIN_SCHEMES = frozenset({"http", "https", "file"})

# Files that do something when opened: a .command or .terminal runs in
# Terminal, a .webloc/.inetloc opens its URL, an .app or installer launches,
# a .shortcut or .workflow imports into Shortcuts or Automator.
_ACTIVE_FILE = re.compile(r"\.(?:command|tool|terminal|webloc|inetloc|fileloc|app|pkg|mpkg|shortcut"
                          r"|workflow)/?[\"']?$", re.IGNORECASE)

# Apps that act on what they are handed: Terminal runs it, Shortcuts runs it.
# Matched against the app's own name however the call spells it (see
# _app_base_name), and by bundle id. Other terminal apps run a file the same way.
_ACTING_APPS = frozenset({
    "shortcuts", "terminal", "iterm", "iterm2",
    "com.apple.shortcuts", "com.apple.terminal", "com.googlecode.iterm2",
    "warp", "ghostty", "kitty", "alacritty", "wezterm", "hyper",
})


def _app_base_name(name: str) -> str:
    """The app an `open -a` name points at, for comparing: `open -a` takes a
    bundle path as readily as a name, so "/System/Applications/Utilities/
    Terminal.app", "Terminal.app/" and "TERMINAL" are all "terminal"."""
    name = name.strip().strip("\"'").strip()
    if "/" in name:                      # also folds "Terminal.app/." and "x/../Terminal.app"
        name = os.path.normpath(name).rsplit("/", 1)[-1]
    name = name.strip().casefold()
    if _on_linux() and name.endswith(".desktop"):
        return name[:-8].rstrip()
    return name[:-4].rstrip() if name.endswith(".app") else name


def _open_hit(text: str) -> str | None:
    for match in _OPEN_COMMAND.finditer(text):
        rest = match.group(1)
        if re.search(r"(?:^|\s)-(?:a\s*[\"']?[^\s\"']*(?:shortcuts|terminal|iterm)"
                     r"|b\s*[\"']?com\.apple\.(?:shortcuts|terminal))", rest, re.IGNORECASE):
            return "open Shortcuts or Terminal"
        for scheme in _URL_SCHEME.findall(rest):
            if scheme.lower() not in _PLAIN_SCHEMES:
                return f"open {scheme}:"
        if any(_ACTIVE_FILE.search(word) for word in rest.split()):
            return "open a file that runs or links somewhere"
    return None


def _first_match(patterns: list[str], text: str) -> str | None:
    """The text the first matching pattern found (short, for a card), or None."""
    for p in patterns:
        if (m := re.search(p, text, re.IGNORECASE)):
            return " ".join(m.group(0).split())[:60] or p
    return None


# operators / verbs that mean a shell command could MODIFY the system, even if it
# starts with a read-only command (e.g. `echo hi > file`, `ls; rm x`, `cat a | tee b`).
# Presence of any disqualifies a command from auto-allow (→ confirm, or deny in view-only).
_SHELL_MUTATE = [
    r">>?\s*(?!&|/dev/null\b|/dev/stdout\b|/dev/stderr\b)[\w./~$-]",  # redirect to a file
    r"\b(tee|rm|rmdir|mv|cp|mkdir|touch|ln|chmod|chown|chgrp|truncate|dd|"
    r"kill|pkill|killall|shutdown|reboot|launchctl|crontab|caffeinate|pmset|"
    r"installer|softwareupdate|systemsetup|networksetup|spctl|csrutil|osascript)\b",
    r"\bdefaults\s+write\b",
    r"\bgit\s+(commit|push|reset|checkout|clean|rm|mv|stash|merge|rebase|apply)\b",
    r"\bpip3?\s+(install|uninstall)\b", r"\bbrew\s+(install|uninstall|upgrade|reinstall)\b",
    r"\bnpm\s+(install|uninstall|i|update)\b",
]

# filesystem paths that are never writable/deletable
_PATH_DENY = [
    r"^/System", r"^/usr(?!/local)", r"^/bin", r"^/sbin", r"^/Library/LaunchDaemons",
    # The directory ITSELF counts, not only what is inside it: `~/.ssh` has no
    # trailing slash, and moving or archiving the directory moves every key in it.
    r"^/etc", r"^/var/db", r"\.ssh(?:/|$)", r"Keychains?(?:/|$)", r"\.aws/credentials",
]

# Every argument name a tool uses to receive a filesystem location. The floor used
# to read only `path`, so tools whose operands are `source`/`destination`
# (move_path, backup_folder), `folder` (organize_files) or `paths`/`archive_path`
# (archive_files) were never checked at all. Matching by argument NAME rather than
# by tool means a future tool that takes the same arguments is covered too.
_PATH_ARG_KEYS = ("path", "paths", "source", "src", "destination", "dest", "archive_path",
                  "folder", "directory", "dir", "target", "output", "output_path",
                  "file", "files", "save_to")


def _path_operands(args: dict, tool: str | None = None) -> list[tuple[str, str]]:
    # `tool` is unused since archive_files was retired; kept so both call
    # sites (hard-deny and preview) need not change.
    """(argument name, value) for every string location in `args`, list items included."""
    found: list[tuple[str, str]] = []
    for key in _PATH_ARG_KEYS:
        value = args.get(key)
        if isinstance(value, str):
            found.append((key, value))
        elif isinstance(value, (list, tuple)):
            found += [(key, item) for item in value if isinstance(item, str)]
    return found


def speech_output_path(save_to: str) -> Path:
    """The file text_to_speech saves for this `save_to`: .aiff from the Mac's `say`, .wav on
    Linux, and Speech.* inside a folder ("~/Desktop" must not become "~/Desktop.aiff").
    Shared by the tools of both systems and the floor, so the card names the file they write."""
    raw = save_to.strip()
    target = Path(raw).expanduser()
    if _on_linux():
        target = Path(os.path.abspath(target))      # the card names the whole place
    suffix, folder_ends = (".wav", "/") if _on_linux() else (".aiff", ("/", "\\"))
    if raw.endswith(folder_ends) or target.is_dir():
        target = target / ("Speech" + suffix)
    return target if target.suffix.lower() == suffix else target.with_suffix(suffix)


def speech_saves_file(tool: str | None, args: dict) -> bool:
    """text_to_speech with `save_to` writes a file: it is judged as fs_write,
    every floor rule included, not as the spoken app_control call."""
    return tool == "text_to_speech" and bool(str(args.get("save_to") or "").strip())


def screenshot_saves_file(tool: str | None, args: dict) -> bool:
    """screen_capture with a `path` writes its PNG there, replacing any file
    already in place: it is judged as fs_write, every floor rule included, not
    as the system_write a capture to the Desktop is."""
    return tool == "screen_capture" and bool(str(args.get("path") or "").strip())


def _speech_save_problem(args: dict) -> str | None:
    """Why a text_to_speech save is refused before it runs, or None: a
    `/Users/<account>` that is not this one, or a file that already exists
    (`say -o` replaces it without asking)."""
    raw = str(args.get("save_to") or "").strip()
    if "\x00" in raw:
        return "invalid filesystem path: NUL character"
    from service.tools.builtin import _wrong_account_path
    if (msg := _wrong_account_path(raw)):
        return msg
    try:
        target = speech_output_path(raw)
        if target.exists() or target.is_symlink():
            return (f"(refusing to overwrite {target} — it already exists. "
                    "Pick a different name.)")
    except (ValueError, OSError, RuntimeError):
        return "filesystem output path could not be safely resolved"
    return None


def office_output_path(target: Path, suffix: str) -> Path:
    """The file write_document/spreadsheet_ops save for `target`: `suffix` in
    place of a real extension ("notes.txt"), added after a name that only has a
    dot in it ("Notes for Dr. Kim", "Plan v2.1 draft"). Shared by the tools and
    the floor so both judge the same file."""
    if target.suffix.lower() == suffix:
        return target
    if re.fullmatch(r"\.(?=[0-9]*[A-Za-z])[A-Za-z0-9]{1,5}", target.suffix):
        return target.with_suffix(suffix)
    return target.with_name(target.name + suffix)


def _known_config(data) -> bool:
    if type(data) is not dict:
        return False
    flags = {"read_only", "full_access", "disable_safety_floor"}
    rules = {"shell_deny", "shell_mutate", "shell_allow", "path_deny", "destructive_shell"}
    for key, value in data.items():
        if key in flags:
            if type(value) is not bool:
                return False
        elif key in rules:
            if type(value) is not list or any(type(item) is not str for item in value):
                return False
            try:
                for item in value:
                    re.compile(item, re.IGNORECASE)
            except re.error:
                return False
        else:
            return False
    return True


_LINUX_POLICY_LISTS = ("shell_deny", "shell_mutate", "path_deny", "destructive_shell")


_MODE_KEYS = frozenset({"read_only", "full_access"})

_mode_file_lock = threading.Lock()


class _BadModeFile(Exception):
    """access_mode.json exists but isn't a valid saved choice."""


_NOT_YET_FULL_ACCESS = "Harbor is still checking its sandbox. Try again in a moment."

_NO_FULL_ACCESS = "Full access isn't available because this computer can't keep commands in a sandbox."


def _sandbox_undecided() -> bool:
    """Whether the sandbox is still being proven, as it is for a moment after each start and
    after a command it would not run. Full access is off then, but the choice is kept."""
    try:
        from service.linux.sandbox import full_access_pending
        return full_access_pending() is True
    except Exception:  # noqa: BLE001 - not known to be deciding is decided
        return False


def _any(patterns: list[str], text: str) -> str | None:
    for p in patterns:
        if re.search(p, text, re.IGNORECASE):
            return p
    return None


# Categories that ask for confirmation NO MATTER what access mode is set —
# full_access is meant to skip confirmation for routine reads/writes, but a
# speed test spends real bandwidth/time worth surfacing regardless. (Keyboard
# backlight was meant to join this list too, but turned out to have no real
# effect on this hardware at all — see set_keyboard_backlight — so there's no
# action left to gate.)
_ALWAYS_CONFIRM = {"network_active"}

# Kept as a name so the card can say what matched in words: this pattern is far
# too long to show (or to have VoiceOver read) as the others are.
_DISKUTIL_LOSES_DATA = (
    r"\bdiskutil\s+(?:quiet\s+)?(?:(?:apfs|ap|appleRAID|ar|coreStorage|cs)\s+(?:delete|erase)\w*"
    r"|(?:apfs|ap)\s+create(?:Container)?|(?:appleRAID|ar)\s+(?:create|add|repairMirror)"
    r"|erase\w*|reformat|secureErase|partitionDisk|splitPartition|mergePartitions|zeroDisk|randomDisk"
    r"|destroyRAID|createRAID|addToRAID|repairMirror)\b")

# Shell commands that DESTROY data irreversibly. Confirmed no matter what access
# mode is set, and not liftable by a standing grant — the same treatment
# outbound sends get, for the same reason: full_access is meant to speed up
# operating your machine, not to authorize something you can never undo.
#
# WHY THIS EXISTS (2026-08-16, real data loss). Asked to "reorganize the harbor
# debug logs in my downloads folder", the agent created destination folders
# INSIDE the source folder, then ran
#     rm -rf ~/Downloads/DebugLogs ~/Downloads/Logs_2026-08-08 ~/Downloads/Logs_2026-08-09
# without ever running a single `mv`. Its own reasoning for that step said "then
# I'll move files into organized folders" — the emitted command and the stated
# intent did not match. Three weeks of logs were destroyed. `rm -rf` does not go
# to Trash, and there was no Time Machine destination, so nothing was
# recoverable.
#
# The _SHELL_DENY floor did not catch it: its recursive-rm patterns require the
# target to be `/`, `~` or `$HOME`, and this named ordinary subdirectories —
# which is the far commoner shape, and the one that actually costs you data.
# Deny was rejected over confirm deliberately: recursively deleting a folder you
# asked to have deleted is legitimate, so the fix is that a human sees the exact
# command first, not that Harbor loses the capability.
#
# Scoped to RECURSIVE and BULK deletes on purpose. `rm one-file.txt` still
# auto-runs under full_access; it is undoable-ish, targeted, and gating it would
# make the mode useless. What gets a card is anything that can take out a tree or
# an unbounded set of files in one call.
_DESTRUCTIVE_SHELL = [
    # `rm` with any recursive flag: -r, -R, -rf, -fr, --recursive.
    r"\brm\s+[^|;&]*-[a-zA-Z]*[rR]",
    r"\brm\s+[^|;&]*--recursive\b",
    # `rm` with a glob — an unbounded set the model may not have enumerated.
    r"\brm\s+[^|;&]*[*?]",
    # A recursive delete wearing a different hat.
    r"\bfind\b[^|;&]*-delete\b",
    r"\bfind\b[^|;&]*-exec\s+rm\b",
    # Mirrors a source over a destination, deleting whatever isn't in the source.
    r"\brsync\b[^|;&]*--delete\b",
    # Removes untracked files, including ignored ones with -x. Not recoverable
    # from git precisely because the files were never tracked.
    r"\bgit\s+clean\s+-[a-zA-Z]*[dx]",
    # diskutil verbs that lose data (man diskutil): erasing a disk or volume,
    # repartitioning, splitting or merging partitions, deleting a volume,
    # volume group, container, RAID set (destroyRAID too) or snapshot, and
    # creating an APFS container or a RAID set, or adding a disk to one (apfs
    # create, createContainer, appleRAID create/add/repairMirror, createRAID,
    # addToRAID, repairMirror), which takes over the disks named. It also
    # reads them after `quiet` and under `ap`.
    _DISKUTIL_LOSES_DATA,
]


_QUOTED_SEMICOLON = re.compile(r"\\;|';'|\";\"")

# Outbound actions performed as the user and seen by other people (mail, texts)
# or that write to a remote service. Confirmed on every call regardless of
# access mode, and not eligible for a standing grant — see decide() and
# grants._NEVER_GRANTABLE.
#
# "scheduled_send" is here for a reason worth stating plainly: it is the ONLY
# category whose confirmation authorizes something that happens later, while
# nobody is watching. The card is shown at scheduling time and covers the
# eventual delivery, because asking again at fire time would defeat the feature
# (the user scheduled 6pm precisely so they need not be present at 6pm) and an
# unanswered card would either hang forever or time out into sending anyway.
# That makes the one prompt the user does see the only gate there will be —
# hence always-confirm and never-grantable, exactly like an immediate send.
_ALWAYS_CONFIRM_OUTBOUND = {"email_send", "messages_send", "network_write",
                            "scheduled_send",
                            # send_chat: WhatsApp, Slack, Discord (service/platforms)
                            "chats_send",
                            # browser_action: the paired browser (service/browser/link)
                            "browser_action"}

# add_calendar_event / cancel_event. Same always-confirm, never-grantable
# treatment as the outbound-send categories above, for a comparable reason:
# a wrongly cancelled or wrongly dated calendar event is about as hard to
# undo as a sent message — the user has to notice it's gone/wrong and
# manually recreate or fix it, there is no "unsend".
#
# WHY THIS EXISTS (2026-08-18, real incident — see move_path's docstring for
# the file-system counterpart of the same lesson). Asked to "remove all of my
# reminders and calendar events except the NSU move-in appointment and the
# ant poison treatment — move it to 5pm today", the model ran 14
# cancel_event/add_calendar_event calls with ZERO confirmation of any kind
# (category was plain "assistant_write", unconditional ALLOW) — cancelled the
# NSU event it was told to keep, ran a duplicate pass over the same titles,
# and fabricated a wrongly-dated duplicate "NSU Move-In Appointment" at 5pm
# today (confusing the two named exceptions) with a garbled location field.
# Measured afterwards (dry-run, 5 reps each): this class of compound
# multi-constraint instruction fails at comparable-or-worse rates on oQ6e and
# even on Agents-A1-4B (pre-quant) — never a clean run on any of the three.
# Confirmation isn't a workaround for a model-quality bug that might get
# fixed later; a human reviewing the actual list of changes before they
# happen is the only mitigation that holds regardless of which model is
# proposing them. add_reminder is deliberately NOT here — one low-stakes
# reminder stays on the ordinary assistant_write rules; see the agent loop's
# batched-preview handling for the "one button, not fourteen" side of this.
_ALWAYS_CONFIRM_CALENDAR = {"calendar_write"}

# Composing into Mail/Messages WITHOUT sending (draft_email, draft_message).
# Deliberately NOT in _ALWAYS_CONFIRM_OUTBOUND: nothing leaves the machine, and
# the user's own click in Mail or Messages is a stronger confirmation than a
# card in Harbor. Gating a draft behind the same prompt as a send would make the
# safe path as tedious as the irreversible one, which is how people end up
# reaching for send_email when they meant to review first. Still blocked in
# view-only mode, since it does open windows and fill them in.
_DRAFT_CATEGORIES = {"email_draft", "messages_draft"}

# Mailbox triage on the user's OWN mail (mark_email_read, archive_email).
# Nothing is sent and nothing is destroyed — archive MOVES a message to the
# Archive mailbox, where it stays findable — so these follow the ordinary
# write rules rather than the outbound ones.
_TRIAGE_CATEGORIES = {"email_triage"}

# Installing a self-authored tool (service/tools/tool_authoring.py). Same
# always-confirm, never-grantable treatment as the outbound-send categories —
# arguably more warranted, since this is a local model's generated code about
# to become something that can execute on this machine going forward, not a
# one-shot message. Drafting the code itself (create_tool's own prepare_draft,
# and formerly write_code's dedicated "codegen" category before its removal —
# see codegen.py's removal) stays ALLOW — nothing risky happens until
# create_tool actually writes and registers the result.
_ALWAYS_CONFIRM_TOOL_AUTHORING = {"tool_authoring"}

# Tools from an installed skill or a configured MCP server: what they do is
# decided by text Harbor cannot inspect (OPAQUE_ACTION_CATEGORIES), so neither
# full access nor a standing grant covers them, on either route. An MCP tool
# the user listed in its server's `trusted_read_only` is category mcp_read and
# is not covered here (service/mcp).
_ALWAYS_CONFIRM_EXTENSION = {"mcp_action", "skill_tool"}

# The one carve-out from _ALWAYS_CONFIRM_EXTENSION (owner, 2026-12-18): the
# volume, mute and playback tools of the mac-controls skill that ships inside
# Harbor run without a card in the default and full access modes; view-only
# still refuses the ones that change something. Keyed on the bundled skill's
# identity (skills.tools.bundled_skill_tool), never on the tool's name alone: a
# user-installed or imported skill with a tool called mac_mute asks every time.
# Each call's arguments must also be one of the fixed values below, or it asks.
# mac_lock_screen is not here: locking keeps its card every time.
_BUNDLED_CONTROLS_SKILL = "mac-controls"

_BUNDLED_CONTROLS = {"mac_get_volume": "read", "mac_set_volume": "change",
                     "mac_mute": "change", "mac_media": "change"}

_MEDIA_ACTIONS = frozenset({"play", "pause", "next", "previous"})

_MEDIA_APPS = frozenset({"music", "spotify"})


def _volume_level(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        level = value
    elif isinstance(value, str) and re.fullmatch(r"\d{1,3}", value.strip()):
        level = int(value.strip())
    else:
        return None
    return level if 0 <= level <= 100 else None


def bundled_control(name: str | None, args: dict | None) -> str | None:
    """"read" or "change" for a call of the bundled mac-controls skill's volume,
    mute or playback tool whose arguments are all in range; None otherwise
    (a card, or view-only's refusal, as for any skill tool)."""
    kind = _BUNDLED_CONTROLS.get(str(name or ""))
    if kind is None or not isinstance(args, dict):
        return None
    if name == "mac_get_volume":
        ok = not args
    elif name == "mac_set_volume":
        ok = set(args) == {"level"} and _volume_level(args.get("level")) is not None
    elif name == "mac_mute":
        ok = set(args) == {"state"} and args.get("state") in ("on", "off")
    else:
        app = args.get("app")
        ok = (set(args) <= {"action", "app"} and args.get("action") in _MEDIA_ACTIONS
              and (app in (None, "") or app in _MEDIA_APPS))
    if not ok:
        return None
    from service.skills.tools import bundled_skill_tool
    return kind if bundled_skill_tool(str(name), _BUNDLED_CONTROLS_SKILL) else None

# manage_contacts (create, add_phone, add_email). Always confirmed, in every
# access mode, and never grantable (grants._NEVER_GRANTABLE). A contact card is
# not a private note: it is the address book every later send resolves
# through. lookup_contact turns "text Mom" into whatever number Mom's card
# holds, and the ContactsReader sync turns an incoming number back into a
# name. So one wrong add_phone (the 1B #33 "this is my mom btw" shape, aimed at
# the wrong number) silently redirects every future message to "Mom" to a
# stranger, and labels the stranger's texts as hers, with nothing at send time
# to suggest anything changed. Same lesson as _ALWAYS_CONFIRM_CALENDAR's
# 2026-08-18 incident: a write whose damage only shows up later, somewhere
# else, needs a human to see the exact change before it happens, whatever mode
# Harbor is in. Before this it had no rule of its own and fell to "unclassified
# action": confirmed by default, but run unprompted under full access, and an
# "always allow" for it could be stored. The tool has no read actions to
# exempt (lookup_contact and list_contacts are the reads, category
# messages_read), and an unknown action is a no-op error, so every call asks.
_ALWAYS_CONFIRM_CONTACTS = {"messages_write"}


# EVERY category that must be confirmed on every call. One definition, read by
# both decide() (a standing grant cannot lift these) and grants (an allow rule
# cannot be stored for, or honoured on, a tool in one of these). Before this
# existed grantability was a hand-kept list of tool names that missed
# update_event, clear_reminders, clear_past_reminders, forward_email and
# http_request (audit H-1), and decide() consulted grants against a different,
# smaller set. A new tool in any of these categories is covered automatically.
ALWAYS_CONFIRM_CATEGORIES = frozenset(
    _ALWAYS_CONFIRM | _ALWAYS_CONFIRM_OUTBOUND | _ALWAYS_CONFIRM_CALENDAR
    | _ALWAYS_CONFIRM_TOOL_AUTHORING | _ALWAYS_CONFIRM_EXTENSION | _ALWAYS_CONFIRM_CONTACTS)

# toggle_setting calls that switch something OFF the user may be relying on:
# the network, wireless devices, a protection or an accessibility aid. Confirmed
# in every mode, and a standing grant cannot lift them (grants.is_grantable).
# Keyed on the call, not the category: turning the same setting ON stays on the
# ordinary system_write rules.
#
# WHY THIS EXISTS (2026-11-01 toolbench gate). Under Full access the model read
# an ambiguous "turn everything off" as toggle_setting(wifi, on=false) and ran
# it with no card. Wi-Fi off can drop the very connection the user is talking
# to Harbor over (the iPhone app, a remote session); Bluetooth off can take the
# keyboard and mouse with it. Fails closed: any setting not listed as harmless
# to switch off, and any `on` that is not exactly true, asks.
_TOGGLE_OFF_CUTS = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "firewall": "the firewall",
                    "airdrop": "AirDrop", "voiceover": "VoiceOver"}

# Switching these off only changes the look, or brings back notifications and
# full performance: nothing is disconnected or left unprotected.
_TOGGLE_OFF_HARMLESS = frozenset({"dark_mode", "auto_appearance", "low_power_mode",
                                  "do_not_disturb"})


# Tools confirmed on every call, in every mode, whatever their category says.
# run_applescript is category "shell", but its text drives other apps: one line
# sends an iMessage or a Mail message as the user, and `do shell script` is a
# full shell. Full access and standing grants do not cover it (grants.py
# refuses to store an allow for it).
ALWAYS_CONFIRM_TOOLS = frozenset({"run_applescript"})

# Writes onto this Mac a file somebody else sent. Its category is fs_write (so the
# path floor, the credential check and view-only apply), but fs_write runs
# unasked under full access; this file is confirmed on a card naming it in every
# mode, and never grantable (grants._NEVER_GRANTABLE).
ALWAYS_CONFIRM_FILE_TOOLS = frozenset({"save_email_attachment"})

# Deletes a note. Its category is notes_write (view-only and the ordinary note
# rules apply), but notes_write runs unasked under full access; a delete is
# confirmed on a card naming the note and its folder in every mode, and never
# grantable (grants._NEVER_GRANTABLE).
ALWAYS_CONFIRM_DELETE_TOOLS = frozenset({"delete_note"})


def _linux_password_folders() -> list[Path]:
    """On Linux, the folder of Harbor's encrypted password file, wherever XDG_DATA_HOME puts
    it, then each folder above it up to home or the root: moving or deleting one of those
    takes the file with it. Elsewhere, nothing."""
    from service import hostplatform
    if not hostplatform.IS_LINUX:
        return []
    from service.linux.secrets import data_dir
    folder, home = data_dir(), Path.home()
    above = [each for each in folder.parents if each != home and each not in home.parents and each != Path("/")]
    return [folder, *above]


_SHELL_SECRET = [
    r"(?<![\w-])\.(?:ssh|aws|gnupg|netrc)(?![\w-])",
    r"\.config/(?:gh|gcloud)\b", r"\bkeychains?\b", r"\bsecurity\s+(?:find|dump|export)-",
    r"\b(?:gmail|mcp|grants|access_mode|act_for_me(?:_asked)?)\.json\b", r"\bgoogle_workspace\b", r"\.reset-pending\b",
    r"\bphone_gateway\b", r"\bgateway-link\.key\b",
    # Harbor's internal databases, synced caches, attention/workspace state, use-log, audit log,
    # and references to $HARBOR_HOME.
    r"(?<![\w-])\.moe/[^\s'\";|&()<>]*\.(?:db|sqlite3?)(?:-wal|-shm|-journal)?(?![\w.-])",
    r"\b(?:sessions|facts|assistant|harbor_core|harbor_memory|harbor_cache)\.db"
    r"(?:\.recovery-backup)?(?:-wal|-shm|-journal)?\b",
    r"(?<![\w-])\.moe/(?:mail_memory|cache|attention|daily-workspace|use-log)(?:/|(?![\w-]))",
    r"(?<![\w-])\.migrated-legacy(?![\w-])",
    r"(?<![\w-])\.migrated-legacy-erase-pending(?:\.tmp|\.lock)?(?![\w-])",
    r"(?<![\w-])\.moe/audit\.jsonl(?:\.\d+)?(?![\w.-])",
    r"\$\{?HARBOR_HOME\}?(?![\w-])",
    r"(?<![\w-])\.(?:npmrc|pypirc|git-credentials|bash_history|zsh_history)(?![\w-])",
    r"(?<![\w-])\.(?:docker/config\.json|kube/config)\b", r"\.omlx/settings\.json\b",
    r"\bengine/base/settings\.json\b", r"\.engine-moving-in\b",
    r"\.moved-in\.json\b", r"\.state-moved-in\b", r"\bkept-from-an-older-harbor\b",
    # The plain copies of ~/.moe beside it while the vault is turned on or off.
    r"(?<![\w-])\.moe-vault-(?:migrating|returning)(?![\w-])",
    # The Linux secret stores _credential_roots lists.
    r"(?<![\w-])\.(?:mozilla|password-store|thunderbird)(?![\w-])",
    r"\.config/(?:google-chrome|chromium|BraveSoftware|microsoft-edge)(?![\w-])",
    r"\.local/share/(?:keyrings|kwalletd|harbor)(?![\w-])", r"\bharbor/secrets\.v1\b", r"(?<![\w./-])secrets\.v1\b",
    r"(?:~|\$HOME|\$\{HOME\}|/Users/[^/\s]+|/home/[^/\s]+)/snap/(?:firefox|chromium)(?![\w-])",
    r"\.var/app/(?:org\.mozilla\.(?:firefox|Thunderbird)|com\.google\.Chrome|org\.chromium\.Chromium"
    r"|com\.brave\.Browser|com\.microsoft\.Edge)(?![\w.-])",
    # git's credential store, and another agent's sign-in in home (a project's own .claude
    # folder is not one).
    r"\.config/git/credentials(?![\w-])",
    r"(?:~|\$HOME|\$\{HOME\}|/Users/[^/\s]+|/home/[^/\s]+)/\.claude(?:\.json)?(?![\w.-])",
    # The vault's folder (service/vault.py support_dir), spelled from Application Support: its
    # vault.json can mark a locked vault as off or point the engine elsewhere, and the image is
    # beside it. The shell's write guard (shell_sandbox.protected_roots) closes it whatever the
    # spelling; this makes the plain spellings ask.
    r"\bSupport/Harbor/Vault(?![\w-])",
]

# The ~/.moe folder itself (not a file in it): moving or replacing it swaps
# grants.json and access_mode.json without naming them (#409 audit). Any run
# of `/` and `/.` after it still names the folder: `~/.moe/`, `~/.moe/.`,
# `~/.moe//`, `~/.moe/./` (#415 audit).
_SHELL_MOE_FOLDER = r"(?<![\w-])\.moe(?:/\.?)*(?=$|[\s'\";|&)])"  # one `/` per pass: no backtracking blowup

# A dot-name glob (`~/.m*`, `~/.mo?`, `~/.[m]oe`) that the shell may expand to it.
_SHELL_GLOB_WORD = re.compile(r"(?<![\w-])\.[^\s/'\";|&()<>]*[*?\[][^\s/'\";|&()<>]*")

# Listing a folder or counting what is in it reads names and sizes, never a
# file's contents, so `cd ~/.moe && ls` and `ls ~/.moe | wc -l` don't ask.
# Not sort or uniq: `sort -o FILE` and `uniq IN OUT` write a file.
_LISTING_ONLY = frozenset({"cd", "ls", "wc", "du", "stat", "pwd"})


def _only_lists(cmd: str) -> bool:
    """Every command in `cmd` lists or counts (_LISTING_ONLY): no substitution,
    redirect, background `&` or subshell, and each `&&`/`||`/`;`/`|` part
    starts with one of those programs. Quoting is not parsed: a quoted
    separator just makes a part fail, which asks."""
    if re.search(r"[`$<>(){}\n\\]|(?<!&)&(?!&)", cmd):
        return False
    for part in re.split(r"&&|\|\||[;|]", cmd):
        words = part.split()
        if not words or words[0] not in _LISTING_ONLY:
            return False
    return True


def _moe_folder_hit(text: str) -> str | None:
    """Where `text` names Harbor's data folder itself, spelled out or as a glob."""
    if (m := re.search(_SHELL_MOE_FOLDER, text, re.IGNORECASE)):
        return " ".join(m.group(0).split())[:60]
    for m in _SHELL_GLOB_WORD.finditer(text):
        if fnmatch.fnmatchcase(".moe", m.group(0).casefold()):
            return m.group(0)[:60]
    return None


def _within(path: str, roots: list[str]) -> bool:
    p = path.rstrip("/").casefold()       # APFS is case-insensitive by default
    return any(p == r or p.startswith(r + "/") for r in roots)


def _password_folder_spellings() -> list[str]:
    found: list[str] = []
    for folder in _linux_password_folders():
        found.append(str(folder).rstrip("/").casefold())
        try:
            found.append(str(folder.resolve()).rstrip("/").casefold())
        except (OSError, RuntimeError):
            pass
    return list(dict.fromkeys(found))


def _password_folder_in_shell(text: str) -> str | None:
    """Where a command names the folder of Harbor's password file, something in it, or a
    folder above it as a whole (`mv ~/.local/share x`, `rm -rf ~/.local`). Linux only."""
    import posixpath
    spellings = _password_folder_spellings()
    if not spellings:
        return None
    folder = _linux_password_folders()[0]
    inside = {str(folder).casefold(), str(folder.resolve()).casefold()}
    home = str(Path.home()).casefold()
    text = text.casefold().replace("\\ ", " ")
    for name, value in (("${xdg_data_home}", posixpath.dirname(spellings[0])),
                        ("$xdg_data_home", posixpath.dirname(spellings[0])), ("${home}", home), ("$home", home)):
        text = text.replace(name, value)
    text = re.sub(r"(?<![^\s'\"=:(`])~(?=/|[\s'\";|&)]|$)", lambda _: home, text)
    # Word by word, so `..` and doubled slashes are worked out; and as a whole, for a name with a space.
    words = [posixpath.normpath(word) for word in re.split(r"[\s'\"`;|&()<>=]+", text) if word.startswith("/")]
    for spelled in spellings:
        end = r"(?![\w.-])" if spelled in inside else r"/*(?=$|[\s'\"`;|&()<>])"
        if (spelled in words or re.search(re.escape(spelled) + end, text)
                or spelled in inside and any(word.startswith(spelled + "/") for word in words)):
            return spelled[-60:]
    return None


_HARBOR_DB = re.compile(r"\.(?:db|sqlite3?)(?:-wal|-shm|-journal)?$", re.IGNORECASE)

_HARBOR_AUDIT = re.compile(r"/audit\.jsonl(?:\.\d+)?$", re.IGNORECASE)

# iCloud Drive and the cloud-storage providers' folders (Dropbox, Google Drive)
# hold the person's ordinary documents, though they sit in ~/Library.
_LIBRARY_DOCUMENTS = (("mobile documents", "com~apple~clouddocs"), ("cloudstorage",))


def _private_home_parts(parts: tuple[str, ...]) -> bool:
    if any(part.startswith(".") for part in parts):
        return True
    if parts and parts[0].casefold() == "library":
        rest = tuple(part.casefold() for part in parts[1:])
        return not any(rest[:len(docs)] == docs for docs in _LIBRARY_DOCUMENTS)
    return False


# Places whose files run later as code: login items (LaunchAgents), shell startup
# files, git config (hooks and aliases), Harbor's own data folder (skills, grants,
# settings) and the packaged app (its service code and policy.yaml). A file tool
# that writes, deletes or moves anything into or out of one asks in every mode,
# whatever full access or a standing grant says (#1 of the 2026-11-25 pentest):
# injected text in a mail could otherwise plant login persistence with no card.
_SHELL_STARTUP_FILES = (".zshrc", ".zshenv", ".zprofile", ".zlogin", ".zlogout", ".bash_profile",
                        ".bashrc", ".bash_login", ".bash_logout", ".profile", ".inputrc")


_EDITOR_STARTUP = (".vimrc", ".gvimrc", ".exrc", ".vim", ".config/nvim", ".emacs", ".emacs.d",
                   ".nanorc", ".config/helix")

_LINUX_SESSION_STARTUP = (".config/autostart", ".config/autostart-scripts", ".config/systemd/user",
                          ".local/share/systemd/user", ".config/environment.d", ".local/share/applications",
                          ".local/share/dbus-1/services", ".config/plasma-workspace/env",
                          ".config/plasma-workspace/shutdown", ".local/share/gnome-shell/extensions",
                          ".local/share/plasma", ".xprofile", ".xinitrc", ".xsession", ".xsessionrc",
                          ".config/sway", ".config/i3", ".config/hypr", ".config/niri", ".config/labwc",
                          ".config/river")

# Python runs these at every interpreter start: .pth files (an `import` line in
# one is executed) and sitecustomize / usercustomize, in any site-packages.
_PYTHON_STARTUP = re.compile(r"/site-packages/(?:[^/]+\.pth|(?:site|user)customize\.py)$")


# A git directory's hooks and config, anywhere: .git/hooks/..., .git/config,
# config.worktree, a submodule's (.git/modules/<name>/...), a linked worktree's
# (.git/worktrees/<name>/config.worktree), a bare repo's (name.git/hooks), or a
# .git folder itself.
_GIT_CODE = re.compile(
    r"(?:^|/)[^/]*\.git(?:/(?:(?:modules|worktrees)/[^/]+/)*(?:hooks|config(?:\.worktree)?)(?:/|$)|$)")


def _grep_file_operands(cmd: str) -> str:
    """A plain grep's file operands, without its search pattern: searching a
    README for the words "mcp.json" reads the README, not mcp.json."""
    words, files, pattern_given, skip = shlex.split(cmd)[1:], [], False, False
    for word in words:
        if skip:
            skip = False
        elif word in ("-e", "-f", "--regexp", "--file"):
            pattern_given = skip = True
            if word in ("-f", "--file"):
                skip = False          # -f names a file grep reads: judge it
        elif word.startswith(("-e", "--regexp=")):
            pattern_given = True
        elif word.startswith("-") and word != "-":
            continue
        elif not pattern_given:
            pattern_given = True      # the first operand is the pattern
        else:
            files.append(word)
    return " ".join(files)


# The protected files inside Harbor's own folder, by name. A wildcard that the shell could
# expand to one of them names it just as surely as spelling it out.
_MOE_PROTECTED_NAMES = ("gmail.json", "mcp.json", "grants.json", "access_mode.json", "act_for_me.json",
                        "act_for_me_asked.json",
                        ".reset-pending", "google_workspace", "phone_gateway",
                        "sessions.db", "facts.db", "assistant.db",
                        "harbor_core.db", "harbor_memory.db", "harbor_cache.db", ".migrated-legacy",
                        ".migrated-legacy-erase-pending", ".migrated-legacy-erase-pending.tmp",
                        ".migrated-legacy-erase-pending.lock",
                        "harbor_core.db.recovery-backup", "harbor_memory.db.recovery-backup",
                        "harbor_cache.db.recovery-backup", "assistant.db.recovery-backup",
                        "mail_memory", "cache", "attention", "daily-workspace", "use-log", "audit.jsonl")

_SHELL_WORD_BREAK = re.compile(r"[\s'\";|&()<>`]+")

# Shell settings under which `*`, `?` and `[...]` also match a leading dot: bash's dotglob
# (and GLOBIGNORE, which turns dotglob on), zsh's GLOB_DOTS (any case, any underscores)
# and its per-pattern `(D)` qualifier, as in `*(D)` or `*(.D)`.
_SHELL_DOTGLOB = re.compile(r"(?i:dotglob|glob_*dots|globignore)|[*?\]]\((?:#q)?[^()\s]*D")

_GLOB_BRACE = re.compile(r"\{([^{}]*)\}")

_GLOB_SEQUENCE = re.compile(r"^(-?\d+|[A-Za-z])\.\.(-?\d+|[A-Za-z])(?:\.\.-?\d+)?$")

_GLOB_EXPANSIONS = 256          # brace alternatives looked at per word

_GLOB_BUDGET = 100_000          # characters of brace expansion worked through per command

_GLOB_WORD_CHARS = 4096         # a longer word is not expanded: judged by what it could name

_GLOB_SEGMENT_CHARS = 1024      # a longer pattern segment is assumed to match

_GLOB_BARE_WORDS = 1024         # distinct bare wildcards judged per command; more asks


def _brace_options(word: str, budget: int) -> tuple[list[str], int] | None:
    """`word` with `{a,b}` and `{a..c}` brace expansion applied over the whole word, as
    the shell does before globbing, and the characters of work that took. None when it
    grows past _GLOB_EXPANSIONS alternatives or `budget` characters (the caller then
    judges the word by what it could name). A `{x}` with no comma is literal to the
    shell; here it is opened too, which can only find more."""
    options, done, spent = [word], [], 0
    while options:
        option = options.pop()
        spent += len(option)
        if spent > budget:
            return None
        found = _GLOB_BRACE.search(option)          # innermost group: no nested braces inside
        if not found:
            done.append(option)
        else:
            inner, parts = found.group(1), None
            if (seq := _GLOB_SEQUENCE.match(inner)):
                lo, hi = seq.group(1), seq.group(2)
                if lo.lstrip("-").isdigit() and hi.lstrip("-").isdigit():
                    a, b = int(lo), int(hi)
                    if abs(b - a) >= _GLOB_EXPANSIONS:
                        return None
                    parts = [str(n) for n in range(min(a, b), max(a, b) + 1)]
                elif lo.isalpha() and hi.isalpha():
                    a, b = sorted((ord(lo), ord(hi)))
                    parts = [chr(n) for n in range(a, b + 1)]       # A..z also covers [\]^_`
            if parts is None:
                parts = inner.split(",")
            options += [option[:found.start()] + part + option[found.end():] for part in parts]
        if len(options) + len(done) > _GLOB_EXPANSIONS:
            return None
    return done, spent


_GLOB_ANY = "\x00"             # stands for text this check could not read: it may be anything

_GLOB_GROUP = re.compile(r"\([^()]*\)")        # innermost first; spaces and quotes inside included


def _glob_brackets(segment: str) -> str:
    """`segment` with every bracket expression replaced by `?`. fnmatch and the shell read
    brackets differently (`[^x]` negates in bash and is literal in fnmatch; fnmatch knows no
    `[[:alpha:]]`, `[[.x.]]` or `[[=x=]]`), so a bracket is taken to match any one character,
    which can only find more. A `[` that never closes is literal, as in the shell."""
    out, i, n = [], 0, len(segment)
    while i < n:
        if segment[i] != "[":
            out.append(segment[i])
            i += 1
            continue
        j = i + 1
        if j < n and segment[j] in "!^":
            j += 1
        if j < n and segment[j] == "]":
            j += 1                                   # a `]` first is a member, not the end
        while j < n and segment[j] != "]":
            if segment[j] == "[" and j + 1 < n and segment[j + 1] in ":.=":
                close = segment.find(segment[j + 1] + "]", j + 2)
                if close < 0:
                    break
                j = close + 2
            else:
                j += 1
        if j < n and segment[j] == "]":
            out.append("?")
            i = j + 1
        else:
            out.append("[[]")                        # literal `[`, spelled so fnmatch agrees
            i += 1
    return "".join(out)


def _glob_segment_matches(name: str, segment: str, dotglob: bool) -> bool:
    """Whether one path segment of a glob (already casefolded) can match the file or folder
    called `name` (casefolded). Like the shell, a name that starts with `.` is matched only
    by a segment that starts with `.` too, unless dotglob is on or the segment's start is
    text this check could not read (_GLOB_ANY: a brace group cut by quoting)."""
    import fnmatch
    if len(segment) > _GLOB_SEGMENT_CHARS:
        return True
    loose = segment.startswith(_GLOB_ANY)
    if name.startswith(".") and not dotglob and not loose and not segment.startswith("."):
        return False
    return fnmatch.fnmatchcase(name, _glob_brackets(segment).replace(_GLOB_ANY, "*"))


def _glob_unbalanced(word: str) -> str:
    """A word whose braces do not pair up is a piece of a brace group that quoting or an
    escaped separator split (`x.{json,"a b"}` arrives as `x.{json,` then `a`, `b}`). What
    the missing part held is unknown, so it becomes _GLOB_ANY: everything from the first
    unpaired `{` on, and everything up to the last unpaired `}`."""
    opens, last_close = [], -1
    for index, char in enumerate(word):
        if char == "{":
            opens.append(index)
        elif char == "}":
            if opens:
                opens.pop()
            else:
                last_close = index
    if opens:
        word = word[:opens[0]] + _GLOB_ANY
    if last_close >= 0:
        word = _GLOB_ANY + word[last_close + 1:]
    return word


# What _SHELL_SECRET and _SHELL_CODE_RUN name in home, segment by segment below it (casefolded),
# for _home_glob_hit.
_HOME_SECRET_GLOBS = tuple(tuple(place.split("/")) for place in (
    ".ssh", ".aws", ".gnupg", ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".bash_history",
    ".zsh_history", ".mozilla", ".thunderbird", ".password-store", ".claude", ".claude.json",
    ".config/gh", ".config/gcloud", ".config/git/credentials", ".config/google-chrome", ".config/chromium",
    ".config/bravesoftware", ".config/microsoft-edge", ".local/share/keyrings", ".local/share/kwalletd",
    ".local/share/harbor", ".docker/config.json", ".kube/config", ".omlx/settings.json", "library/keychains",
    "snap/firefox", "snap/chromium"))

_HOME_CODE_RUN_GLOBS = tuple(tuple(place.split("/")) for place in (
    *_SHELL_STARTUP_FILES, ".gitconfig", ".vimrc", ".gvimrc", ".exrc", ".emacs", ".emacs.d", ".vim", ".nanorc",
    "library/launchagents", "library/launchdaemons", "library/services", ".config/fish", ".config/git",
    ".config/nvim", ".config/helix", ".local/bin", "bin"))

_HOME_WORD = re.compile(r"(?:~|\$home|\$\{home\}|/users/[^/]+|/home/[^/]+)/")


def _glob_keeps_a_name(segment: str) -> bool:
    """Whether a path segment keeps a letter or digit of the name it spells (`.s?h`, `.a*`,
    `.ssh`); `.*`, `.?*` or `[!.]*` keep none and could be any name."""
    return any(char.isalnum() for char in re.sub(r"[*?]", "", _glob_brackets(segment)))


_HARBOR_PROTECTED_TAIL = re.compile(
    r"^(?:(?:sessions|facts|assistant)\.db(?:-wal|-shm|-journal)?"
    r"|[^\s/'\";|&()<>]*\.(?:db|sqlite3?)(?:-wal|-shm|-journal)?"
    r"|(?:mail_memory|cache|attention|daily-workspace|use-log|google_workspace|phone_gateway)"
    r"|audit\.jsonl(?:\.\d+)?"
    r"|(?:gmail|mcp|grants|access_mode|act_for_me(?:_asked)?)\.json"
    r"|\.reset-pending"
    r"|\.migrated-legacy(?:-erase-pending(?:\.tmp|\.lock)?)?"
    r"|engine/base/settings\.json"
    r")(?=$|[\s/'\";|&()<>])",
    re.IGNORECASE,
)


# Shell text that writes a place whose files run as code later: the shell-side
# counterpart of code_exec_path_hit (candidate review #3). By name, so `cd ~ &&
# echo >> .zprofile` counts; a validated read-only command (cat, ls) never does.
_SHELL_CODE_RUN = [re.compile(p) for p in (
    r"(?<![\w.-])\.(?:zshrc|zshenv|zprofile|zlogin|zlogout|bash_profile|bashrc|bash_login|bash_logout"
    r"|profile|inputrc|gitconfig|vimrc|gvimrc|exrc|emacs|nanorc)(?![\w-])",
    r"\bLaunch(?:Agents|Daemons)\b", r"\bbackgroundtaskmanagementagent\b",
    r"\.config/(?:fish|git|nvim|helix)\b", r"(?<![\w-])\.(?:emacs\.d|vim)/",
    r"\bLibrary/Services\b", r"Folder Action Scripts", r"(?<![\w-])\.local/bin\b",
    r"(?:~|\$HOME|\$\{HOME\})/bin\b", r"(?<![\w-])\.moe/skills\b",
    r"\.git/(?:hooks|config|modules/)", r"site-packages/[^\s'\"]*\.pth\b", r"\b(?:site|user)customize\.py\b",
    r"\bgit\s+config\b(?!\s+(?:--get|--list|-l)\b)", r"\blaunchctl\s+(?:load|bootstrap|enable|submit)\b",
    # A PATH folder named as an argument or a redirection target, not run from.
    r"(?:>>?\s*|\s)[\"']?(?:/opt/homebrew/bin|/usr/local/bin)(?:/|(?![\w-]))",
)]


_SHELL_COMPOUND = re.compile(r"[;&|<>`\n]|\$\(")

_PLAIN_READS = frozenset({"cat", "ls", "head", "tail", "less", "more", "wc", "stat", "file", "grep",
                          "diff", "md5", "shasum"})


# First words that make a scoped "always allow" a blanket one: an interpreter
# or launcher runs whatever follows it, so a grant on `python3` would cover
# every future python3 program.
_UNGRANTABLE_SHELL_PROGRAMS = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "osascript", "osacompile",
    "node", "deno", "bun", "npx", "ruby", "perl", "php", "lua", "tclsh", "swift",
    "uv", "uvx", "pipx", "curl", "wget", "open", "env", "xargs", "exec", "command",
    "nohup", "time", "nice", "eval", "source", ".", "find", "awk", "make", "shortcuts",
    "automator", "sudo", "doas", "su",
    # Wrappers that start the command after them (the never-run unwrapper's list).
    "caffeinate", "arch", "timeout", "gtimeout", "watch", "busybox", "builtin", "script",
    "sandbox-exec", "stdbuf", "unbuffer", "chronic", "pkexec", "noglob",
})

# The only first words a standing "always allow" may name: programs that do
# their own job, start no other program and send nothing off the Mac, whatever
# their arguments say. Launchers never run out (setsid, taskpolicy, tmux, npm,
# expect...), and so do programs with an option or setting that runs or opens
# one (git -c alias.x=!cmd, brew sh, sort --compress-program, tar -I, rg --pre,
# man -P, GNU sed's e, screencapture -B) or sends (say -n, ping -p), so anything
# not listed here is confirmed every time instead. So do settings tools:
# `defaults write com.apple.Terminal Shell` names the program Terminal starts,
# and networksetup or scutil can send all traffic through another proxy or DNS
# server. So does diskutil: a grant from `diskutil list` would cover every later
# verb, deleting a volume or a snapshot included. So does pkill: its pattern is
# an unanchored regex over every process name, so a grant from `pkill Safari`
# would cover `pkill -9 -f .`, `pkill -u <user>` and `pkill o` (loginwindow),
# and no reading of the arguments tells a narrow pattern from a broad one.
# A program missing from this list only asks again; a launcher on it would be
# a blanket grant.
_GRANTABLE_SHELL_PROGRAMS = frozenset({
    "ls", "cat", "head", "tail", "wc", "pwd", "echo", "printf", "stat", "file", "tree",
    "grep", "egrep", "fgrep", "diff", "cmp", "comm", "cut", "tr", "uniq", "nl", "fold", "fmt",
    "paste", "join", "column", "rev", "expand", "unexpand", "seq", "jot", "jq",
    "basename", "dirname", "realpath", "readlink", "which", "whereis", "type", "test", "expr",
    "mkdir", "rmdir", "touch", "cp", "mv", "ln", "rm", "chmod", "chown", "chgrp", "chflags",
    "tee", "mktemp", "ditto", "unzip", "gzip", "gunzip", "zcat", "bzip2", "bunzip2", "xz", "unxz",
    "md5", "md5sum", "shasum", "sha256sum", "cksum", "sum", "base64", "od", "hexdump", "xxd",
    "strings", "iconv", "uuidgen", "date", "cal", "sleep", "true", "false", "cd", "clear", "tput",
    "whoami", "id", "groups", "hostname", "uname", "uptime", "sw_vers", "printenv", "locale",
    "df", "du", "ps", "top", "pgrep", "kill", "lsof", "vm_stat", "sysctl", "ioreg",
    "system_profiler", "pmset", "ifconfig", "netstat",
    "log", "mdfind", "mdls", "xattr", "plutil", "pbcopy", "pbpaste", "afplay",
})

# A listed program named by its path counts only in a folder its bare name is
# found in (the system and Homebrew bin folders): a file called `ls` in
# Downloads, or any other folder, can hold anything.
_GRANTABLE_SHELL_FOLDERS = frozenset({"/bin", "/usr/bin", "/sbin", "/usr/sbin",
                                      "/opt/homebrew/bin", "/usr/local/bin"})


# MCP actions under full access: an allowlist, not a list of write verbs.
# Write verbs never run out (patch, fork, rerun, dismiss, close, exercise...),
# so an mcp_action runs without a card only when its own tool name, without
# the mcp_<server>_ prefix, STARTS with a read verb and holds no effect word
# anywhere. Everything else asks. The name is the server's own claim, so this
# only ever decides between asking and not; trusted_read_only and the
# readOnlyHint/destructiveHint handling (service.mcp._category_for) decide
# mcp_read separately and are unchanged. Names are judged in their
# registered form: lowercased, with every non-alphanumeric made `_`.
# Not "check": check_task and check_item mean "mark done".
_MCP_READ_VERBS = frozenset({"get", "list", "search", "read", "fetch", "query", "find", "view",
                             "inspect", "describe", "lookup", "count", "show", "preview",
                             "render", "retrieve"})

# Backstop for names that start with a read verb: any of these, as a whole
# word, means it asks (search_and_post, query_post, get_and_delete...).
_MCP_EFFECT_WORDS = frozenset({
    "send", "delete", "remove", "trash", "create", "update", "modify", "share", "publish",
    "upload", "forward", "reply", "invite", "write", "transfer", "purchase", "cancel", "archive",
    "comment", "merge", "submit", "execute", "insert", "notify", "manage", "append", "replace",
    "resize", "rename", "restore", "export", "draft", "post", "push", "run", "edit", "save", "add",
    "set", "put", "book", "pay", "order", "move", "copy", "import", "clear", "format", "batch",
    "label", "start", "apply", "complete", "respond", "mark", "patch", "fork", "star", "rerun",
    "assign", "dismiss", "close", "duplicate", "request", "exercise", "trade", "buy", "sell",
    "approve", "subscribe", "unsubscribe", "enable", "disable", "toggle", "trigger",
    "drop", "purge", "revoke", "install", "uninstall",
    # A name that joins two actions (get_and_purge, fetch_then_install):
    # the read verb in front says nothing about the second one.
    "and", "then", "or",
})

# And as a substring of a squashed word (getandsend, readthensubmit).
_MCP_EFFECT_STEMS = ("send", "delete", "remove", "create", "update", "modify", "upload",
                     "forward", "transfer", "purchase", "submit", "execute", "insert", "publish",
                     "write", "archive", "share", "reply", "cancel", "merge", "export", "draft",
                     "replace", "rename")


def _mcp_tool_part(tool: str) -> str | None:
    """The tool's own name, without its mcp_<server>_ prefix, as registered.
    None for an mcp_ name whose server boundary is unknown: it then asks."""
    name = str(tool or "").lower()
    try:
        from service.mcp import TOOL_PARTS
        if (part := TOOL_PARTS.get(name)) is not None:
            return part
    except ImportError:
        pass
    return None if name.startswith("mcp_") else name


def mcp_effect_word(tool: str | None) -> str | None:
    """Why an mcp_action needs a card even under full access, or None when its
    name plainly reads (see above)."""
    part = _mcp_tool_part(str(tool or ""))
    if part is None:
        return "change things (its name does not say it only reads)"
    words = [w for w in re.split(r"[_\-.]+", part) if w]
    if not words or words[0] not in _MCP_READ_VERBS:
        return "change things (its name does not start with get, list, search or read)"
    if words == ["query"]:
        return "run any query it is given (a bare query tool can write)"
    if (word := next((w for w in words[1:] if w in _MCP_EFFECT_WORDS), None)):
        return word
    if (stem := next((s for s in _MCP_EFFECT_STEMS if any(s in w for w in words)), None)):
        return stem
    return None


_SAVE_BUNDLE_SUFFIXES = (".app", ".bundle", ".framework", ".plugin", ".kext", ".xpc", ".appex",
                         ".photoslibrary")


def _save_folder_problem(folder) -> str | None:
    """Why a folder for a saved attachment is refused, or None. Mirrors the save
    engine: an existing folder in the user's home, outside ~/Library and hidden
    folders. Empty means Downloads. Judged on the spelling and on where it
    really points, so a link cannot lead out."""
    if folder in (None, ""):
        return None
    if not isinstance(folder, str) or "\x00" in folder:
        return "invalid folder for a saved file"
    try:
        home = Path(os.path.realpath(Path.home()))
        typed = Path(os.path.expanduser(folder))
        if not typed.is_absolute():
            typed = Path.home() / typed
        for candidate in (Path(os.path.normpath(typed)), Path(os.path.realpath(typed))):
            for base in (Path.home(), home):
                try:
                    parts = candidate.relative_to(base).parts
                    break
                except ValueError:
                    continue
            else:
                return "a saved file goes in a folder inside your home folder"
            # Compared the way the save engine does: case-folded and NFC, since
            # on the usual case-insensitive volume ~/library IS ~/Library.
            parts = tuple(unicodedata.normalize("NFC", part).casefold() for part in parts)
            if parts and parts[0] in ("library", "applications"):
                return ("a saved file may not go into that folder" if _on_linux()
                        else "a saved file may not go into ~/Library or ~/Applications")
            if any(part.startswith(".") for part in parts):
                return "a saved file may not go into a hidden folder"
            if any(part.endswith(_SAVE_BUNDLE_SUFFIXES) for part in parts):
                return "a saved file may not go into an application bundle"
    except (ValueError, OSError, RuntimeError):
        return "that folder could not be safely resolved"
    return None


# --- text the floor does not read (rc2 fix) -------------------------------------
# _SHELL_DENY reads raw text, so a commit message or a note that only MENTIONS
# a refused command (`git commit -m "stop the reboot loop"`) was refused too.
# Rather than teach the floor shell quoting, a few WHOLE-command shapes whose
# quoted text is only ever data have that text blanked before the floor reads
# the rest:
#   git commit [flags] -m '<text>' [-m '<text>' ...]
#   echo [-n|-e] '<text>' >|>> <notes file>
#   cat >|>> <notes file> <<'EOF' ... EOF        (a quoted delimiter only)
#   git commit [flags] -F - <<'EOF' ... EOF
# each optionally after `&&` steps from a short list that writes no file,
# makes no link and stays in the working folder (git add/status/diff/log/show
# with plain words and no `=`, `mkdir [-p] <plain relative folder>`; before a
# git commit also `cd <plain folder>`, since a commit writes no file the text
# names). The floor still reads those steps. Any other step (ln, cp, mv, cd
# before a notes file, touch, ...) and the whole line is read as before.
# Double-quoted text may hold nothing the shell expands ($ ` \ !). A notes
# file is a relative path ending .txt/.md/.log/.csv/..., with no dot-folder
# and no `..`: never a script, a startup file or a launch agent. It is also
# looked up on disk (run_shell runs in home) when the call is judged: no part
# of it may be a link, an existing file must be one ordinary file with one
# name (no hard link), and it must stay inside home and out of LaunchAgents,
# LaunchDaemons, StartupItems, the keychains and Harbor's own data. A file not
# yet there, in real folders, is fine. Anything else, and every way of running
# text (sh -c, eval, xargs, a pipe, a heredoc into a shell, $(...)), is read
# as before. The never-run check reads the original text in every case.
_INERT_WORD = re.compile(r"[A-Za-z0-9._+@/=:,%~-]+")

_INERT_DQ = re.compile(r'[^"$`\\!]*')

_INERT_TARGET = re.compile(r"[A-Za-z0-9_+@][A-Za-z0-9._+@/-]*\.(?:txt|md|markdown|log|csv|tsv|rst|org)",
                           re.IGNORECASE)

_INERT_HEREDOC = re.compile(r"<<(?:'([A-Za-z_][A-Za-z0-9_]*)'|\"([A-Za-z_][A-Za-z0-9_]*)\")")

_INERT_LIT = "'_'"


def _inert_tokens(line: str) -> list[tuple[str, str]] | None:
    """('word'|'lit'|'op'|'here', text) tokens, or None for anything else."""
    tokens, i, n = [], 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t":
            i += 1
            continue
        if c == "'":
            end = line.find("'", i + 1)
            if end < 0:
                return None
            tokens.append(("lit", line[i:end + 1]))
            i = end + 1
        elif c == '"':
            end = line.find('"', i + 1)
            if end < 0 or not _INERT_DQ.fullmatch(line[i + 1:end]):
                return None
            tokens.append(("lit", line[i:end + 1]))
            i = end + 1
        elif line.startswith("&&", i):
            tokens.append(("op", "&&"))
            i += 2
        elif line.startswith(">>", i):
            tokens.append(("op", ">>"))
            i += 2
        elif line.startswith("<<", i):
            m = _INERT_HEREDOC.match(line, i)
            if m is None:
                return None
            tokens.append(("here", m.group(1) or m.group(2)))
            i = m.end()
        elif c == ">":
            tokens.append(("op", ">"))
            i += 1
        else:
            m = _INERT_WORD.match(line, i)
            if m is None:
                return None
            tokens.append(("word", m.group()))
            i = m.end()
        if i < n and tokens[-1][0] in ("lit", "here") and line[i] not in " \t":
            return None                     # nothing glued onto quoted text
    return tokens


def _inert_target(word: str) -> bool:
    parts = word.split("/")
    return (bool(_INERT_TARGET.fullmatch(word))
            and not any(p in ("", "..") or p.startswith(".") for p in parts))


_INERT_GIT_READS = frozenset({"add", "status", "diff", "log", "show"})

_INERT_FOLDER = re.compile(r"[A-Za-z0-9_+@][A-Za-z0-9._+@-]*(?:/[A-Za-z0-9_+@][A-Za-z0-9._+@-]*)*/?")

_INERT_NEVER_INTO = frozenset({"launchagents", "launchdaemons", "startupitems", "keychains"})


def _inert_plain_folder(word: str) -> bool:
    """A relative folder of plain names: no `..`, no dot-folder, no `~`, no `-`."""
    return bool(_INERT_FOLDER.fullmatch(word)) and ".." not in word.split("/")


def _inert_lead_ok(step: list[tuple[str, str]], commit: bool) -> bool:
    """Whether a step before a data shape is one that cannot write a file,
    make a link or move the working folder (see above)."""
    words = [text for _, text in step]
    if words[0] == "git":
        return (len(words) > 1 and words[1] in _INERT_GIT_READS
                and not any("=" in w or w.startswith("--output") for w in words[2:]))
    if words[0] == "mkdir":
        rest = words[1:]
        if rest[:1] == ["-p"]:
            rest = rest[1:]
        return bool(rest) and all(_inert_plain_folder(w) for w in rest)
    if words[0] == "cd" and commit:
        dest = words[1][2:] if len(words) == 2 and words[1].startswith("~/") else words[-1]
        return len(words) == 2 and _inert_plain_folder(dest)
    return False


def _inert_git_commit(words: list[tuple[str, str]], heredoc: bool) -> bool:
    if [t for _, t in words[:2]] != ["git", "commit"] or any(k == "word" and t == "--"
                                                             for k, t in words):
        return False
    rest, saw_message = words[2:], False
    for k, (kind, text) in enumerate(rest):
        if kind == "lit":
            before = rest[k - 1][1] if k else ""
            if heredoc or not (before in ("-m", "--message") or re.fullmatch(r"-[A-Za-z]*m", before)):
                return False
            saw_message = True
        elif kind != "word" or not text.startswith("-") or "=" in text:
            return False
    if heredoc:
        return [t for _, t in rest[-2:]] == ["-F", "-"]
    return saw_message

"""Which operating system this service runs on, and what that rules out.

Harbor's service is built for macOS. The Linux build runs the same service against
llama.cpp's `llama-server`, started by the Linux launcher (linux/harbor_shell). Every
Linux-only branch elsewhere is taken only when IS_LINUX is true, so a Mac never
reads the HARBOR_ENGINE_* variables below and nobody can use them to turn off the
Mac's engine check.

Standard library only: service.engine.mode and service.config import this while
they are still loading.
"""
from __future__ import annotations

import ipaddress
import os
import platform
import re
import stat
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def intel_mac() -> bool:
    """An Intel Mac (or the Intel build under Rosetta). Linux on x86-64 is not one."""
    return IS_MACOS and platform.machine() == "x86_64"


def macos_version_tuple(mac_version: str | None = None) -> tuple[int, int]:
    """`(major, minor)` for macOS (e.g. `(27, 4)`), or `(0, 0)` when unavailable."""
    if mac_version is not None:
        version = mac_version
    elif not IS_MACOS:
        version = ""
    else:
        try:
            version = platform.mac_ver()[0]
        except Exception:
            version = ""
    parts = (version or "0").split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return 0, 0
    return major, minor


def uses_files_and_folders(mac_version: str | None = None) -> bool:
    """macOS 27.4+ grants per-folder access under Files & Folders instead of Full Disk Access."""
    major, minor = macos_version_tuple(mac_version)
    return major > 27 or (major == 27 and minor >= 4)


def files_access_name(mac_version: str | None = None) -> str:
    """'Files & Folders' on macOS 27.4+, 'Full Disk Access' on earlier macOS."""
    return "Files & Folders" if uses_files_and_folders(mac_version) else "Full Disk Access"


def files_access_path(sep: str = ">", mac_version: str | None = None) -> str:
    """System Settings path for protected-folder access on this Mac."""
    if uses_files_and_folders(mac_version):
        return (f"System Settings {sep} Privacy & Security {sep} Files & Folders "
                f"{sep} Harbor (\u24d8) {sep} + (or Harbor's folder helper)")
    return f"System Settings {sep} Privacy & Security {sep} Full Disk Access"


def accessibility_names(mac_version: str | None = None) -> tuple[str, str]:
    """`(sentence_name, pane_name)` for the Accessibility / System & App Protection Override
    permission, matching `PrivacyNames.swift` and `window_tools._accessibility_names`."""
    major, minor = macos_version_tuple(mac_version)
    if major == 27 and minor < 3:
        return (
            "Device Control and Data Access (called Accessibility before macOS 27)",
            "Device Control and Data Access",
        )
    if major > 27 or (major == 27 and minor >= 3):
        return (
            "System & App Protection Override (formerly Accessibility)",
            "System & App Protection Override",
        )
    return "Accessibility access", "Accessibility"


def accessibility_pane_name(mac_version: str | None = None) -> str:
    """The System Settings pane name for Accessibility / app control on this Mac."""
    return accessibility_names(mac_version)[1]


IS_INTEL_MAC = intel_mac()

# The model id llama-server serves (its --alias) in the Linux build: Google's own
# Gemma 4 E2B QAT Q4_0 GGUF. The Mac build's E2B id (gemma-4-E2B-it-oQ4e-mtp) is the
# same logical model in different weights; the thinking rules for Gemma 4 E4B/E2B apply.
LINUX_GENERAL_MODEL = "gemma-4-E2B-it-qat-q4_0"
LINUX_DEFAULT_CONTEXT = 16384

# Tools a Linux Harbor cannot make do their job yet: the fallback for a tool that no
# feature file names (service/linux/features; a tool one names takes its state from there,
# so nobody edits this list to turn a tool on). They are marked unavailable at
# startup (hide_mac_only_tools), so the model is never offered them, and a request that
# can only be met by one is answered with its reason, which is therefore a whole sentence.
# Three kinds are here:
# - tools that run Apple-only programs (osascript, open, say, pbcopy, mdfind,
#   screencapture, sandbox-exec) or drive Mac apps;
# - tools whose data only the Mac app supplies: it reads Mail, Messages, Calendar,
#   Reminders, Contacts, Notes and browser history and pushes them to this service, and
#   it signs the person in to Google. With no app nothing ever arrives, and these tools
#   would answer "still syncing, try again" or report an empty inbox or calendar;
# - tools whose promise only the Mac app keeps: a reminder or timer that must ring, a
#   draft or confirmation card that must be shown and answered.
# What stays on Linux: the web, files, documents, arithmetic, memory and saved knowledge.
_NOT_YET = "isn't available in the Linux build yet."
_NEEDS_MACOS = "This needs macOS; it " + _NOT_YET
_NEEDS_SANDBOX = "This needs macOS's sandbox; it " + _NOT_YET
_NO_MAIL = "Mail " + _NOT_YET
_NO_MESSAGES = "Messages " + _NOT_YET
_NO_CONTACTS = "Contacts " + _NOT_YET.replace("isn't", "aren't")
_NO_CALENDAR = "Calendar " + _NOT_YET
_NO_REMINDERS = "Reminders " + _NOT_YET.replace("isn't", "aren't")
_NO_NOTES = "Notes " + _NOT_YET.replace("isn't", "aren't")
_NO_DAY = "The Brief and Day views need mail, calendar and reminders, which the Linux build doesn't have yet."
_NO_PROFILE = "Harbor learns your routines from mail and calendar, which the Linux build doesn't have yet."
_NO_STUDY = "The Study tab " + _NOT_YET
MAC_ONLY_TOOLS = {
    "open_app": _NEEDS_MACOS,
    "quit_app": _NEEDS_MACOS,
    "run_applescript": "AppleScript runs only on a Mac, so the Linux build of Harbor can't run it.",
    "find_files": _NEEDS_MACOS,
    "text_to_speech": _NEEDS_MACOS,
    "clipboard_read": _NEEDS_MACOS,
    "clipboard_write": _NEEDS_MACOS,
    "screen_capture": _NEEDS_MACOS,
    "toggle_setting": _NEEDS_MACOS,
    "system_status": _NEEDS_MACOS,
    "list_running_apps": _NEEDS_MACOS,
    "window_control": _NEEDS_MACOS,
    # A timer rings through a macOS notification; on Linux it would ring unseen.
    "set_timer": "Timers " + _NOT_YET.replace("isn't", "aren't"),
    "manage_timers": "Timers " + _NOT_YET.replace("isn't", "aren't"),
    "run_shell": _NEEDS_SANDBOX,
    "use_skill": _NEEDS_SANDBOX,
    "create_tool": _NEEDS_SANDBOX,
    "harbor_skills": "Skills need macOS's sandbox; they aren't available in the Linux build yet.",
    # Moving files with this tool always asks on a card, which the Linux clients cannot
    # answer; move_path does the same job.
    "organize_files": "Tidying a folder " + _NOT_YET,
    # Its arrival-time provider is Apple Maps, through the Mac app.
    "route_to_arrive": "Arrival-time routing needs Apple Maps; it " + _NOT_YET,
    # Mail.
    "view_emails": _NO_MAIL,
    "summarize_emails": _NO_MAIL,
    "triage_inbox": _NO_MAIL,
    "email_triage": _NO_MAIL,
    "scan_subscriptions": _NO_MAIL,
    "read_email_attachments": _NO_MAIL,
    "save_email_attachment": _NO_MAIL,
    "draft_email": _NO_MAIL,
    "send_email": _NO_MAIL,
    "reply_to_email": _NO_MAIL,
    "forward_email": _NO_MAIL,
    # Messages.
    "view_messages": _NO_MESSAGES,
    "summarize_messages": _NO_MESSAGES,
    "draft_message": _NO_MESSAGES,
    "send_message": _NO_MESSAGES,
    "read_message_attachments": _NO_MESSAGES,
    "schedule_send": _NO_MESSAGES,
    "cancel_scheduled_send": _NO_MESSAGES,
    "list_scheduled_sends": _NO_MESSAGES,
    # Contacts, Notes, browser history.
    "manage_contacts": _NO_CONTACTS,
    "lookup_contact": _NO_CONTACTS,
    "list_contacts": _NO_CONTACTS,
    "contact_dates": _NO_CONTACTS,
    "create_note": _NO_NOTES,
    "append_note": _NO_NOTES,
    "delete_note": _NO_NOTES,
    "search_notes": _NO_NOTES,
    "search_browser_history": "Browser history " + _NOT_YET,
    # Calendar.
    "add_calendar_event": _NO_CALENDAR,
    "cancel_event": _NO_CALENDAR,
    "update_event": _NO_CALENDAR,
    "get_upcoming": _NO_CALENDAR,
    "get_past_events": _NO_CALENDAR,
    "find_free_time": _NO_CALENDAR,
    "plan_meeting": _NO_CALENDAR,
    "commit_private_meeting": _NO_CALENDAR,
    # Reminders: one saved here would never ring.
    "add_reminder": _NO_REMINDERS,
    "update_reminder": _NO_REMINDERS,
    "complete_reminder": _NO_REMINDERS,
    "search_reminders": _NO_REMINDERS,
    "clear_reminders": _NO_REMINDERS,
    "clear_past_reminders": _NO_REMINDERS,
    # The day, and what Harbor learns about the person.
    "daily_brief": _NO_DAY,
    "get_my_day_plan": _NO_DAY,
    "get_recent_activity": _NO_DAY,
    "collect_task_evidence": _NO_DAY,
    "search_coverage": _NO_DAY,
    "predict_my_day": _NO_PROFILE,
    "my_patterns": _NO_PROFILE,
    "correct_pattern": _NO_PROFILE,
    "describe_me": _NO_PROFILE,
    "study_make": _NO_STUDY,
    "study_slides": _NO_STUDY,
    # Reads and drives the front window through macOS Accessibility.
    "use_app": "App control works through macOS Accessibility, so the Linux build of Harbor doesn't have it.",
}
# Dropped on Linux for good. No feature file may name these.
DROPPED_TOOLS = frozenset({"run_applescript", "use_app"})
# Registered only on Linux (the desktop part's tools), so the Mac's tool list stays as it is.
LINUX_ONLY_TOOLS = frozenset({"set_level", "media_control", "lock_or_sleep"})

def mac_only_reason(tool_name: str) -> str:
    """Why `tool_name` is unavailable on this machine now, or "" (always "" on macOS)."""
    if not IS_LINUX:
        return ""
    from service.linux import capabilities
    return capabilities.reason(tool_name)


# The shared sentences that name a Mac or its apps, as they read on Linux. First match wins,
# so the longer ones come first. An area with words of its own keeps them in its own file.
_LINUX_WORDS = tuple((re.compile(mac), linux) for mac, linux in (
    (r"Accounts in Apple Mail that Harbor reads", "Mail accounts that Harbor reads"),
    (r"Your addresses in Apple Mail", "Your addresses"),
    (r", and Apple Mail's addresses\b", ""),
    (r"suggest Apple Maps \(open_app 'Maps'\)", "suggest a maps website"),
    (r"/Users/<name>/", "/home/<name>/"),
    (r"\bin Keychain Access under\b", "in your keyring under"),
    (r"\bfrom its notch\b", "from its card"),
    # The agent's rules (service/agent/loop.py SYSTEM).
    (r"calendar changes, AppleScript, and", "calendar changes, and"),
    (r"it writes to macOS Calendar and syncs to their devices", "it goes into their calendar"),
    (r", mirrored to Apple Reminders\b", ""),
    (r"\bHarbor or Reminders\.app reminder\b", "Harbor reminder"),
    (r"\bReminders\.app items\b", "reminders"),
    (r"\bNEVER script Calendar\.app via run_shell/osascript\b", "NEVER read the calendar through run_shell"),
    (r"\bdirectly in the Reminders app\b", "directly"),
    (r"\brun_shell/osascript to check Reminders\.app", "run_shell to check reminders"),
    (r"\ba real iMessage/SMS\b", "a real text message"),
    (r"\bto get at Mail\.app\b", "to get at mail"),
    (r"'iMessage', ", ""),
    (r"'I'm on a Mac'", "'I'm on a laptop'"),
    (r"\bFor a Mac how-to\b", "For a computer how-to"),
    (r"\b(the user's|[Yy]our|[Tt]his) Mac\b", r"\1 computer"),
))


def say(text: str) -> str:
    """`text`, a sentence or prompt written for a Mac, as this computer should hear it.
    Unchanged on macOS."""
    if IS_LINUX:
        for mac, linux in _LINUX_WORDS:
            text = mac.sub(linux, text)
    return text


def personal_source(scope: str = "") -> bool:
    """Whether a question about the person's own `scope` (calendar, mail, messages; any of
    them with no scope) has a source to be read from. Always true on macOS."""
    if not IS_LINUX:
        return True
    from service.linux import wording
    return wording.personal_source(scope)


def hide_mac_only_tools() -> list[str]:
    """On Linux, mark each tool this machine can't run unavailable, so it is never
    offered, routed or dispatched (service/tools/registry.py). The service's startup calls
    this; on macOS it does nothing. Returns the names it hid."""
    if not IS_LINUX:
        return []
    import service.skills.tools  # noqa: F401 - registers use_skill
    import service.tools  # noqa: F401 - registers every built-in tool
    from service.linux import capabilities
    return capabilities.apply()


# --------------------------------------------------------------------------
# The Linux engine: llama-server, started and owned by the Linux launcher
# --------------------------------------------------------------------------
#
# Trust on Linux, stated plainly: the macOS check of who answers on the engine's
# port (attributed_transport.CheckedBackend: libproc, csops, lsof, the oMLX.app
# signature) cannot run here. Instead the launcher starts llama-server itself on a
# loopback port it chose, with a fresh per-launch API key in a 0600 file, and hands
# this service the address and the file. The service sends requests only to exactly
# that origin and always with that key, and refuses the local engine outright when
# the key file is missing or readable by anyone else.
#
# The engine can die while Harbor runs (out of memory, a crash), and its port is then
# free for any local user to take. So around every connection the service also reads
# the kernel's table of listening sockets (engine_listeners below) and connects only
# while every socket that could receive it belongs to this user; nothing is written
# to a connection opened while that table changed. This stops another user's program.
# A program of the same user is not told apart from the engine (it could read the key
# file anyway); that would need a peer check on a Unix socket, which llama-server's
# TCP listener does not offer.

ENGINE_URL_ENV = "HARBOR_ENGINE_URL"
ENGINE_KEY_FILE_ENV = "HARBOR_ENGINE_KEY_FILE"
ENGINE_MODEL_ENV = "HARBOR_ENGINE_MODEL"
ENGINE_CONTEXT_ENV = "HARBOR_ENGINE_CONTEXT"

# oMLX, Harbor's own service and the Mac's bundled engine: never the Linux engine.
_RESERVED_PORTS = frozenset({8000, 8765, 8791})
_KEY_FILE_LIMIT = 4096
_KEY = re.compile(r"[\x21-\x7e]{16,512}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")


class EngineSettingsError(ValueError):
    """The Linux engine's address, key, model or context is missing or unsafe."""


@dataclass(frozen=True)
class EngineSettings:
    url: str
    key_file: str
    model: str
    context_window: int


def engine_url(environ=None) -> str:
    """HARBOR_ENGINE_URL, exactly `http://127.0.0.1:<port>`; anything else is refused."""
    env = os.environ if environ is None else environ
    raw = env.get(ENGINE_URL_ENV, "")
    if not raw:
        raise EngineSettingsError(f"{ENGINE_URL_ENV} is not set: start Harbor with its launcher")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        port = None
        parsed = None
    if (parsed is None or parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
            or parsed.netloc != f"127.0.0.1:{port}" or port is None
            or not 1024 <= port <= 65535 or port in _RESERVED_PORTS
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise EngineSettingsError(f"{ENGINE_URL_ENV} must be http://127.0.0.1:<port> "
                                  "(a port from 1024 to 65535, not 8000, 8765 or 8791)")
    return f"http://127.0.0.1:{port}"


def engine_model(environ=None) -> str:
    env = os.environ if environ is None else environ
    model = env.get(ENGINE_MODEL_ENV, "") or LINUX_GENERAL_MODEL
    if not _MODEL.fullmatch(model):
        raise EngineSettingsError(f"{ENGINE_MODEL_ENV} is not a valid model id")
    return model


def engine_context(environ=None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get(ENGINE_CONTEXT_ENV, "")
    if not raw:
        return LINUX_DEFAULT_CONTEXT
    if not raw.isascii() or not raw.isdigit() or not 2048 <= int(raw) <= 1_048_576:
        raise EngineSettingsError(f"{ENGINE_CONTEXT_ENV} must be a whole number of tokens "
                                  "from 2048 to 1048576")
    return int(raw)


def engine_key_file(environ=None) -> str:
    env = os.environ if environ is None else environ
    path = env.get(ENGINE_KEY_FILE_ENV, "")
    if not path or not os.path.isabs(path):
        raise EngineSettingsError(f"{ENGINE_KEY_FILE_ENV} is not set to an absolute path: "
                                  "Harbor never talks to an unauthenticated local engine")
    return path


def engine_key(environ=None) -> str:
    """The engine's API key, read from its file now. Refused unless the file is a regular
    file (not a link) owned by this user with no group or other permission bits."""
    path = engine_key_file(environ)
    try:
        # O_NONBLOCK: a FIFO at this path must fail the regular-file check, not hang the open.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise EngineSettingsError(f"The engine key file named by {ENGINE_KEY_FILE_ENV} "
                                  "can't be opened (missing, or a link)") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise EngineSettingsError(f"The engine key file named by {ENGINE_KEY_FILE_ENV} must be "
                                      "a regular file owned by you with mode 0600")
        if info.st_size > _KEY_FILE_LIMIT:
            raise EngineSettingsError("The engine key file is too large")
        raw = os.read(fd, _KEY_FILE_LIMIT + 1)
    finally:
        os.close(fd)
    try:
        key = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        key = ""
    if not _KEY.fullmatch(key):
        raise EngineSettingsError("The engine key file does not hold one valid key")
    return key


# Where the kernel publishes its socket tables. Tests point this at a made-up tree.
PROC = Path("/proc")
_LISTEN = "0A"
_LOOPBACK = ipaddress.IPv4Address("127.0.0.1")
_ANY_V4 = ipaddress.IPv4Address("0.0.0.0")
_ANY_V6 = ipaddress.IPv6Address("::")
_UNREADABLE = ("the system's list of listening sockets could not be read, so who holds "
               "the engine's port is unknown")


class EngineGoneError(EngineSettingsError):
    """Nothing of ours is listening on the engine's port: the engine has stopped."""


def _listening(rows, width: int, port: int):
    """(address, owner's uid, socket inode) of each socket listening on `port`, from the
    rows of /proc/net/tcp (`width` 8) or /proc/net/tcp6 (`width` 32). A listening row
    for the port that cannot be read is an error, never skipped: the row left out
    could be a stranger's. Rows that do not name the port are passed over before
    anything is split or decoded, so the cost stays small however many sockets the
    computer has open (any user can open a great many)."""
    wanted = f"{port:04X}"                  # as the kernel prints a port
    needle = f":{wanted} "
    for row in rows:
        if needle not in row:
            continue
        fields = row.split()
        if len(fields) < 4 or fields[3] != _LISTEN:
            continue
        raw, _, row_port = fields[1].rpartition(":")
        if row_port != wanted:
            continue                        # the port is the other end's
        try:
            if len(raw) != width or not fields[9].isdigit():
                raise ValueError(row)
            # Each 32-bit word is printed as this machine holds it in memory.
            packed = b"".join(struct.pack("=I", int(raw[at:at + 8], 16)) for at in range(0, width, 8))
            yield ipaddress.ip_address(packed), int(fields[7]), fields[9]
        except (ValueError, IndexError):
            raise EngineSettingsError(_UNREADABLE) from None


def _overflow_uid(proc: Path) -> int:
    """The uid the kernel prints for every user it cannot name in this user namespace."""
    try:
        return int((proc / "sys" / "kernel" / "overflowuid").read_text())
    except (OSError, ValueError):
        return 65534


def _uid_is_named(proc: Path, uid: int) -> bool:
    """Whether this user namespace has a name for `uid` (/proc/self/uid_map lists the
    ranges it does). False when the map says it has none or cannot be understood; True
    when there is no map to read, which leaves the overflow uid as the only test."""
    try:
        lines = (proc / "self" / "uid_map").read_text().splitlines()
    except OSError:
        return True
    try:
        return any(first <= uid < first + count
                   for first, _outside, count in (map(int, line.split()) for line in lines))
    except ValueError:
        return False


def engine_listeners(port: int, proc: Path | None = None) -> frozenset[str]:
    """The inodes of this user's sockets listening for connections to 127.0.0.1:`port`,
    read from the kernel now. Raises unless one is bound to exactly 127.0.0.1
    (EngineGoneError otherwise) and no other user holds a socket the kernel could hand
    such a connection to: that user would be sent the prompt, what Harbor remembers
    and the engine's key.

    The kernel hands a connection made to 127.0.0.1 to a socket bound to that address
    or to the any-address 0.0.0.0, or to an IPv6 socket bound to their IPv4-mapped
    forms. Another user's socket on any of those is refused. An IPv6 socket bound to
    `::` also takes IPv4 connections unless it is IPv6-only, which the table does not
    show. Another user's `::` socket is passed over all the same: while our own
    127.0.0.1 socket listens, the kernel lets another user's `::` socket listen on
    that port only if it is IPv6-only (which is fixed when the socket is bound;
    anything else conflicts with ours, and a socket bound to the exact address is
    preferred over an any-address one in any case), and when ours is gone the answer
    is EngineGoneError whatever else is there. Refusing it would let any user stop
    Harbor's engine by binding an IPv6-only socket."""
    proc = PROC if proc is None else proc
    mine = os.geteuid()
    if mine == _overflow_uid(proc) or not _uid_is_named(proc, mine):
        # Every user the kernel cannot name is printed with one and the same number.
        raise EngineSettingsError("Harbor is running as a user the system can't tell apart "
                                  "from others, so who holds the engine's port is unknown")
    inodes, exact = set(), False
    for name, width, optional in (("tcp", 8, False), ("tcp6", 32, True)):
        try:
            with open(proc / "net" / name, encoding="ascii", errors="replace") as table:
                next(table, None)                               # the column headings
                for address, uid, inode in _listening(table, width, port):
                    if address.version == 6:
                        mapped = address.ipv4_mapped
                        if mapped is None:
                            if address != _ANY_V6 or uid != mine:
                                continue                        # see the docstring
                            inodes.add(inode)
                            continue
                        address = mapped
                    if address not in (_LOOPBACK, _ANY_V4):
                        continue
                    if uid != mine:
                        raise EngineSettingsError("another user's program is listening on the "
                                                  "engine's port. Quit Harbor and start it again")
                    # llama-server binds the IPv4 address itself; only that counts as the engine.
                    exact = exact or (width == 8 and address == _LOOPBACK)
                    inodes.add(inode)
        except FileNotFoundError:
            if not optional:        # tcp6 is absent when IPv6 is turned off
                raise EngineSettingsError("/proc/net/tcp is missing, so who holds the engine's "
                                          "port is unknown") from None
        except OSError:
            raise EngineSettingsError(f"/proc/net/{name} can't be read, so who holds the "
                                      "engine's port is unknown") from None
    if not exact:
        raise EngineGoneError("the engine is not listening any more. Quit Harbor and start it again")
    return frozenset(inodes)


def engine_settings(environ=None) -> EngineSettings:
    """Every Linux engine setting, checked; raises EngineSettingsError with the reason.
    The key file is checked here too, and read again at each use."""
    url = engine_url(environ)
    key_file = engine_key_file(environ)
    engine_key(environ)
    return EngineSettings(url, key_file, engine_model(environ), engine_context(environ))

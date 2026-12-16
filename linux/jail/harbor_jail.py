#!/usr/bin/env python3
"""harbor-jail: run one command so that it cannot reach Harbor, its secrets or the desktop.

    python3 -I -S harbor_jail.py '<policy JSON>' -- <argv...>

service/linux/sandbox.py writes the policy and is the only caller. The environment is the
caller's, less the names of the desktop's own services. Standard library only:
it runs on the bundled Python with -I -S, before anything untrusted, once per command.

Two forms:

- "bwrap": bubblewrap gives the command its own view of the files, its own processes and,
  with no network asked for, its own empty network. What is hidden is simply not there.
- "landlock": for a system where bubblewrap may not start (Ubuntu 24.04 as it
  ships). Landlock can only allow, so the command gets a list of folders.

Both end in the same last step (confine), inside whatever bubblewrap made: no new
privileges, Landlock rules for network ports, then a seccomp filter. The filter is what
keeps a command off the session bus, the keyring, the display server, Docker and Harbor's
own sockets: it refuses every Unix socket that could be connected to a name, so it holds
whatever the socket's path is, and for the abstract ones no path rule can see.

Anything that cannot be applied ends the run before the command starts (exit 125, with
a line starting "harbor-jail:"). There is no weaker fallback here or in the caller.

The caller (service/linux/sandbox.py Command) hands over two files it has open, so nothing
of a command is on the command line of systemd-run, which would expand ${NAME} in it and
write it to the journal:

- what to run: {"policy": ..., "argv": [...]}, sealed.
- the report. "started" is written just before the command starts, and sealed, so a command
  can't change it. If that can't be written, the command isn't started. The caller seals it
  too when it reads it: without "started" there, nothing ran and nothing will. The exit
  code and what is printed prove nothing, since a command can do both.
"""
from __future__ import annotations

import ctypes
import fcntl
import json
import os
import platform
import shlex
import signal
import stat
import struct
import sys

REFUSED = 125
ORDER, REPORT = 3, 4                    # where the caller's two files are, from the first step on
# Nothing on PATH is ever looked up.
BWRAPS = ("/usr/bin/bwrap",)
SYSTEMD_RUN = "/usr/bin/systemd-run"
# How to reach the keyring, the desktop and Harbor. The seccomp filter is what keeps a
# command off them; without the names it isn't told where they are either.
_SESSION = ("DBUS_SESSION_BUS_ADDRESS", "DBUS_STARTER_ADDRESS", "DBUS_STARTER_BUS_TYPE", "DISPLAY", "XAUTHORITY",
            "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "XDG_RUNTIME_DIR", "XDG_SESSION_ID", "SSH_AUTH_SOCK",
            "GPG_AGENT_INFO", "GNOME_KEYRING_CONTROL", "NOTIFY_SOCKET", "LISTEN_FDS", "LISTEN_PID",
            "INVOCATION_ID", "JOURNAL_STREAM", "PULSE_SERVER", "ICEAUTHORITY", "SESSION_MANAGER")


class Refused(Exception):
    """The jail could not be made exactly as asked, so nothing is run."""


# --- seccomp ----------------------------------------------------------------------------

AUDIT_ARCH = {"x86_64": 0xC000003E, "aarch64": 0xC00000B7}
# From the kernel's syscall tables. linux/jail/jail_live_check.py compares every number
# with the C headers of the machine it runs on.
SYSCALLS = {
    "x86_64": {
        "ioctl": 16, "socket": 41, "connect": 42, "sendto": 44, "sendmsg": 46, "socketpair": 53,
        "clone": 56, "chmod": 90, "chown": 92, "lchown": 94, "ptrace": 101, "syslog": 103,
        "personality": 135, "vhangup": 153, "pivot_root": 155, "adjtimex": 159, "chroot": 161,
        "acct": 163, "settimeofday": 164, "mount": 165, "umount2": 166, "swapon": 167, "swapoff": 168,
        "reboot": 169, "sethostname": 170, "setdomainname": 171, "iopl": 172, "ioperm": 173,
        "init_module": 175, "delete_module": 176, "quotactl": 179, "clock_settime": 227,
        "kexec_load": 246, "add_key": 248, "request_key": 249, "keyctl": 250, "fchownat": 260,
        "fchmodat": 268, "unshare": 272, "perf_event_open": 298, "name_to_handle_at": 303,
        "open_by_handle_at": 304, "clock_adjtime": 305, "sendmmsg": 307, "setns": 308,
        "process_vm_readv": 310, "process_vm_writev": 311, "kcmp": 312, "finit_module": 313,
        "kexec_file_load": 320, "bpf": 321, "userfaultfd": 323},
    "aarch64": {
        "ioctl": 29, "umount2": 39, "mount": 40, "pivot_root": 41, "chroot": 51, "fchmodat": 53,
        "fchownat": 54, "vhangup": 58, "quotactl": 60, "acct": 89, "personality": 92, "unshare": 97,
        "kexec_load": 104, "init_module": 105, "delete_module": 106, "clock_settime": 112,
        "syslog": 116, "ptrace": 117, "reboot": 142, "sethostname": 161, "setdomainname": 162,
        "settimeofday": 170, "adjtimex": 171, "socket": 198, "socketpair": 199, "connect": 203,
        "sendto": 206, "sendmsg": 211, "add_key": 217, "request_key": 218, "keyctl": 219, "clone": 220,
        "swapon": 224, "swapoff": 225, "perf_event_open": 241, "name_to_handle_at": 264,
        "open_by_handle_at": 265, "clock_adjtime": 266, "setns": 268, "sendmmsg": 269,
        "process_vm_readv": 270, "process_vm_writev": 271, "kcmp": 272, "finit_module": 273,
        "bpf": 280, "userfaultfd": 282, "kexec_file_load": 294}}
# One numbering for every architecture since Linux 5.1.
SHARED = {"io_uring_setup": 425, "io_uring_enter": 426, "io_uring_register": 427, "open_tree": 428,
          "move_mount": 429, "fsopen": 430, "fsconfig": 431, "fsmount": 432, "fspick": 433,
          "clone3": 435, "pidfd_getfd": 438, "mount_setattr": 442, "quotactl_fd": 443,
          "landlock_create_ruleset": 444, "landlock_add_rule": 445, "landlock_restrict_self": 446,
          "fchmodat2": 452}
# The last call this filter was written with in mind (mseal). A newer one answers "no such
# call", which programs already handle, instead of being let through unread.
LAST_KNOWN_SYSCALL = 462

# Refused outright. io_uring could open and connect a socket without any socket call the
# filter sees; the rest changes mounts, namespaces or the machine, reads other processes,
# or reaches the kernel's own key store.
NEVER = ("io_uring_setup", "io_uring_enter", "io_uring_register", "open_tree", "move_mount", "fsopen",
         "fsconfig", "fsmount", "fspick", "mount_setattr", "mount", "umount2", "pivot_root", "chroot",
         "unshare", "setns", "ptrace", "process_vm_readv", "process_vm_writev", "kcmp", "pidfd_getfd",
         "add_key", "request_key", "keyctl", "bpf", "perf_event_open", "userfaultfd",
         "name_to_handle_at", "open_by_handle_at", "init_module", "finit_module", "delete_module",
         "kexec_load", "kexec_file_load", "reboot", "swapon", "swapoff", "acct", "quotactl",
         "quotactl_fd", "settimeofday", "clock_settime", "adjtimex", "clock_adjtime", "iopl", "ioperm",
         "syslog", "sethostname", "setdomainname", "personality", "vhangup")
# Landlock has no rule for modes and owners, so in that form a command can change them on a
# file it can't read, by name. Owners are refused. Modes can't be (git needs chmod), only the
# ones that would let other accounts write or run a file as this one; what a command did to
# the mode of Harbor's own folders is put back afterwards (service/linux/sandbox.py watched).
NEVER_WITHOUT_BWRAP = ("chown", "lchown", "fchownat")
_MODE_ARGUMENT = {"chmod": 1, "fchmodat": 2, "fchmodat2": 2}
_NEVER_MODES = 0o6002

_LD, _AND, _JEQ, _JGE, _JSET, _RET = 0x20, 0x54, 0x15, 0x35, 0x45, 0x06
ALLOW, _ERRNO = 0x7FFF0000, 0x00050000
_EPERM, _ENOSYS = 1, 38
_CLONE_NEW = 0x7E020000          # every CLONE_NEW* flag clone() takes
_MSG_FASTOPEN = 0x20000000
_TIOCSTI, _TIOCLINUX = 0x5412, 0x541C
AF_UNIX, AF_INET, AF_INET6, AF_NETLINK = 1, 2, 10, 16
SOCK_STREAM, SOCK_DGRAM, SOCK_SEQPACKET, _SOCK_TYPE = 1, 2, 5, 0xF


def _deny(code: int = _EPERM) -> int:
    return _ERRNO | code


def _arg(index: int) -> tuple:
    """Load the low 32 bits of an argument: all the kernel itself reads of these ints, so
    set high bits cannot make the filter and the kernel see different values."""
    return (_LD, 0, 0, 16 + 8 * index)


def _ret(value: int) -> tuple:
    return (_RET, 0, 0, value)


def _one_of(values, *, then: int) -> list[tuple]:
    """Return `then` when the loaded value is one of `values`, else fall through."""
    out = []
    for value in values:
        out += [(_JEQ, 0, 1, value), _ret(then)]
    return out


def seccomp_rules(machine: str, *, network: bool, bwrap: bool) -> list[tuple]:
    """The filter as (code, jump-if-true, jump-if-false, constant) instructions."""
    if machine not in AUDIT_ARCH:
        raise Refused(f"no system-call filter for {machine}")
    number = {**SYSCALLS[machine], **SHARED}
    # Another calling convention (32-bit programs on a 64-bit kernel) numbers its calls
    # differently, so none of it is let through.
    rules = [(_LD, 0, 0, 4), (_JEQ, 1, 0, AUDIT_ARCH[machine]), _ret(_deny()), (_LD, 0, 0, 0)]
    # x32 calls set this bit; the same line answers for calls newer than this filter.
    rules += [(_JGE, 0, 1, LAST_KNOWN_SYSCALL + 1), _ret(_deny(_ENOSYS))]

    def when(name: str, body: list[tuple]) -> None:
        rules.extend([(_JEQ, 0, len(body), number[name]), *body])

    for name in (*NEVER, *(() if bwrap else NEVER_WITHOUT_BWRAP)):
        if name in number:
            when(name, [_ret(_deny())])
    for name, place in () if bwrap else _MODE_ARGUMENT.items():
        if name in number:
            when(name, [_arg(place), (_JSET, 0, 1, _NEVER_MODES), _ret(_deny()), _ret(ALLOW)])
    # clone3 keeps its flags in memory, where a filter can't read them. "No such call"
    # makes the C library use clone, whose flags it can.
    when("clone3", [_ret(_deny(_ENOSYS))])
    when("clone", [_arg(0), (_JSET, 0, 1, _CLONE_NEW), _ret(_deny()), _ret(ALLOW)])
    # Typing into the terminal a command was started from.
    when("ioctl", [_arg(1), *_one_of((_TIOCSTI, _TIOCLINUX), then=_deny()), _ret(ALLOW)])
    # A connected pair is fine. A datagram pair is not: it can still be pointed at a name.
    when("socketpair", [_arg(0), (_JEQ, 1, 0, AF_UNIX), _ret(_deny()), _arg(1), (_AND, 0, 0, _SOCK_TYPE),
                        *_one_of((SOCK_STREAM, SOCK_SEQPACKET), then=ALLOW), _ret(_deny())])
    if not network:
        when("socket", [_ret(_deny())])
    else:
        # Plain TCP and UDP only. MPTCP and SCTP are streams Landlock's port rules don't see.
        stream = [_arg(2), *_one_of((0, 6), then=ALLOW), _ret(_deny())]
        datagram = [_arg(2), *_one_of((0, 17, 1, 58), then=ALLOW), _ret(_deny())]
        inet = [_arg(1), (_AND, 0, 0, _SOCK_TYPE), (_JEQ, 0, len(stream), SOCK_STREAM), *stream,
                (_JEQ, 0, len(datagram), SOCK_DGRAM), *datagram, _ret(_deny())]
        netlink = [_arg(2), *_one_of((0,), then=ALLOW), _ret(_deny())]     # the interface list
        when("socket", [_arg(0), (_JEQ, 0, len(netlink), AF_NETLINK), *netlink,
                        (_JEQ, 1, 0, AF_INET), (_JEQ, 0, len(inet), AF_INET6), *inet, _ret(_deny())])
        # A first packet that also connects skips the port check on connect().
        for name, flags in (("sendto", 3), ("sendmsg", 2), ("sendmmsg", 3)):
            when(name, [_arg(flags), (_JSET, 0, 1, _MSG_FASTOPEN), _ret(_deny()), _ret(ALLOW)])
    rules.append(_ret(ALLOW))
    if len(rules) > 4096 or any(not 0 <= jump <= 255 for rule in rules for jump in rule[1:3]):
        raise Refused("the system-call filter is too long")
    return rules


# --- the kernel, through ctypes -----------------------------------------------------------

_libc = None
_PR_SET_PDEATHSIG, _PR_SET_SECCOMP, _PR_SET_CHILD_SUBREAPER, _PR_SET_NO_NEW_PRIVS = 1, 22, 36, 38


def _c():
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
        _libc.syscall.restype = ctypes.c_long
    return _libc


def _prctl(option: int, value=0, pointer=None) -> None:
    zero = ctypes.c_ulong(0)
    second = pointer if pointer is not None else zero
    if _c().prctl(ctypes.c_int(option), ctypes.c_ulong(value), second, zero, zero):
        raise Refused(f"prctl {option}: {os.strerror(ctypes.get_errno())}")


def apply_seccomp(*, network: bool, bwrap: bool) -> None:
    rules = seccomp_rules(platform.machine(), network=network, bwrap=bwrap)
    code = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *rule) for rule in rules))
    # struct sock_fprog: a 16-bit length, padding, a pointer.
    program = ctypes.create_string_buffer(struct.pack("HP", len(rules), ctypes.addressof(code)))
    _prctl(_PR_SET_SECCOMP, 2, ctypes.byref(program))


_FS = {"execute": 1, "write_file": 1 << 1, "read_file": 1 << 2, "read_dir": 1 << 3, "remove_dir": 1 << 4,
       "remove_file": 1 << 5, "make_char": 1 << 6, "make_dir": 1 << 7, "make_reg": 1 << 8,
       "make_sock": 1 << 9, "make_fifo": 1 << 10, "make_block": 1 << 11, "make_sym": 1 << 12,
       "refer": 1 << 13, "truncate": 1 << 14, "ioctl_dev": 1 << 15}
_FS_READ = _FS["execute"] | _FS["read_file"] | _FS["read_dir"]
_FS_WRITE = (_FS["write_file"] | _FS["remove_dir"] | _FS["remove_file"] | _FS["make_dir"] | _FS["make_reg"]
             | _FS["make_fifo"] | _FS["make_sym"] | _FS["refer"] | _FS["truncate"])
# The rights that make sense on a file rather than a folder.
_FS_FILE = _FS["execute"] | _FS["read_file"] | _FS["write_file"] | _FS["truncate"] | _FS["ioctl_dev"]
_NET_BIND, _NET_CONNECT = 1, 2
_RULE_PATH, _RULE_PORT = 1, 2
# Below 3 a file could be emptied by name whatever the rules say.
LANDLOCK_FILES_ABI, LANDLOCK_PORTS_ABI = 3, 4


def landlock_abi() -> int:
    """The kernel's Landlock version; 0 when it has none or it is switched off."""
    found = _c().syscall(ctypes.c_long(SHARED["landlock_create_ruleset"]), None, ctypes.c_size_t(0),
                         ctypes.c_uint32(1))
    return max(0, int(found))


class _Landlock:
    def __init__(self, *, files: bool, ports: bool):
        abi = landlock_abi()
        if files and abi < LANDLOCK_FILES_ABI or ports and abi < LANDLOCK_PORTS_ABI:
            raise Refused(f"this kernel's Landlock (version {abi}) is too old")
        handled = 0
        if files:
            handled = (1 << 16) - 1 if abi >= 5 else (1 << 15) - 1
        self.handled = handled
        # struct landlock_ruleset_attr, as long as this kernel knows it.
        attr = struct.pack("QQQ", handled, (_NET_BIND | _NET_CONNECT) if ports else 0, 3)
        size = 24 if abi >= 6 else 16 if abi >= 4 else 8
        self.fd = int(_c().syscall(ctypes.c_long(SHARED["landlock_create_ruleset"]), attr[:size],
                                   ctypes.c_size_t(size), ctypes.c_uint32(0)))
        if self.fd < 0:
            raise Refused(f"Landlock: {os.strerror(ctypes.get_errno())}")

    def _add(self, kind: int, attr) -> None:
        if _c().syscall(ctypes.c_long(SHARED["landlock_add_rule"]), ctypes.c_int(self.fd),
                        ctypes.c_int(kind), attr, ctypes.c_uint32(0)):
            raise Refused(f"Landlock rule: {os.strerror(ctypes.get_errno())}")

    def allow_path(self, path: str, rights: int) -> None:
        try:
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError:
            return                      # gone, so there is nothing to allow
        try:
            mode = os.fstat(fd).st_mode
            if stat.S_ISLNK(mode):
                return                  # its target is judged by its own rules
            rights &= self.handled if stat.S_ISDIR(mode) else self.handled & _FS_FILE
            if rights:
                self._add(_RULE_PATH, struct.pack("=Qi", rights, fd))
        finally:
            os.close(fd)

    def allow_ports(self, ports, access: int) -> None:
        for port in ports:
            self._add(_RULE_PORT, struct.pack("QQ", access, port))

    def enforce(self) -> None:
        if _c().syscall(ctypes.c_long(SHARED["landlock_restrict_self"]), ctypes.c_int(self.fd),
                        ctypes.c_uint32(0)):
            raise Refused(f"Landlock: {os.strerror(ctypes.get_errno())}")
        os.close(self.fd)


# --- which paths ---------------------------------------------------------------------------

def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def carve(folder: str, out: list[str], *, listdir=os.listdir, isdir=None) -> list[str]:
    """The paths that together are `folder` without anything in or under `out`.

    `folder` itself when nothing in `out` lies inside it. Otherwise its children, each
    carved in turn: a list of what is allowed, so a folder in `out` that does not exist
    yet is left out as well, and nothing new can be made beside it at that level."""
    isdir = isdir or (lambda p: os.path.isdir(p) and not os.path.islink(p))
    if any(_inside(folder, each) for each in out):
        return []
    if not any(_inside(each, folder) for each in out):
        return [folder]
    if not isdir(folder):
        return []
    try:
        names = sorted(listdir(folder))
    except OSError:
        return []
    return [path for name in names
            for path in carve(os.path.join(folder, name), out, listdir=listdir, isdir=isdir)]


SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32", "/etc", "/opt",
          "/nix/store", "/gnu/store", "/run/current-system")
_DEVICES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom")
_RESOLVERS = ("/run/systemd/resolve", "/run/NetworkManager/resolv.conf", "/run/resolvconf")


_FIELDS = {"form": str, "view": str, "read": list, "write": list, "give": list, "work": list, "hide": list,
           "freeze": list, "names": bool, "net": str, "ports": list, "cwd": str, "python": str, "bwrap": str,
           "scope": bool, "memory": int, "tasks": int, "cpu": int}


def _policy(text: str) -> dict:
    """The policy, checked. A field this version doesn't know, or of another type, refuses
    the run: a rule the caller asked for must never be skipped silently.

    view     "host": the whole machine but `hide`, with `freeze` read-only.
             "empty": only the system, `read` and `write` (less `hide` and `freeze`),
             `give` (read-only) and `work` (writable).
    names    landlock form only: the names of everything may be listed, so `ls ~` works.
             For the fixed read-only commands; Landlock can't list one folder alone.
    net      "none", "only" `ports`, or every port "except" `ports`.
    memory, tasks, cpu    megabytes, processes, seconds; 0 is no limit.
    """
    try:
        data = json.loads(text)
    except ValueError:
        raise Refused("the policy is not JSON") from None
    if not isinstance(data, dict) or set(data) != set(_FIELDS):
        raise Refused("the policy's fields are not the ones this version knows")
    for name, kind in _FIELDS.items():
        if type(data[name]) is not kind:
            raise Refused(f"the policy's {name} is malformed")
    if (data["form"] not in ("bwrap", "landlock") or data["view"] not in ("host", "empty")
            or data["net"] not in ("none", "only", "except")):
        raise Refused("the policy asks for something this version does not know")
    for name in ("read", "write", "give", "work", "hide", "freeze"):
        for path in data[name]:
            if (not isinstance(path, str) or not path.startswith("/") or "\0" in path or path == "/"
                    or os.path.normpath(path) != path):
                raise Refused(f"the policy's {name} holds a path that is not absolute and plain")
    if not all(type(port) is int and 1 <= port <= 65535 for port in data["ports"]):
        raise Refused("the policy's ports are malformed")
    if data["bwrap"] not in BWRAPS or min(data["memory"], data["tasks"], data["cpu"]) < 0:
        raise Refused("the policy's values are malformed")
    return data


def _outermost(paths) -> list[str]:
    """`paths` without those inside another one, in order."""
    out: list[str] = []
    for path in sorted(set(paths)):
        if not any(_inside(path, each) for each in out):
            out.append(path)
    return out


def _pins(roots) -> list[str]:
    """The folders above `roots` that this user could rename, which would carry a hidden or
    frozen folder away and leave its name free for a new one. A folder that is itself a
    mount point can't be renamed, so each is mounted on itself. The paths hold no links:
    service/linux/sandbox.py resolves them and watches the links itself."""
    out = []
    for root in roots:
        path = "/"
        for part in root.strip("/").split("/")[:-1]:
            movable = os.access(path, os.W_OK)
            path = os.path.join(path, part)
            if movable and os.path.isdir(path):
                out.append(path)
    return sorted(set(out))


def bwrap_argv(policy: dict, inner: list[str]) -> list[str]:
    """The bubblewrap command line. Order matters: a later mount covers an earlier one."""
    out = [policy["bwrap"], "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
           "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL"]
    if policy["net"] == "none":
        out.append("--unshare-net")
    hide = _outermost(policy["hide"])
    freeze = [path for path in _outermost(policy["freeze"]) if os.path.exists(path) and not os.path.islink(path)]
    if policy["view"] == "host":
        out += ["--bind", "/", "/", "--tmpfs", "/run", "--dev", "/dev", "--proc", "/proc"]
        # cgroup.kill and the like belong to this person, so a command could end their other apps.
        out += ["--ro-bind", "/sys", "/sys"]
        for path in ("/run/media", "/run/current-system"):
            out += ["--bind-try", path, path]
        if os.path.isdir("/tmp/.X11-unix"):
            out += ["--tmpfs", "/tmp/.X11-unix"]
        for path in _pins([*hide, *freeze]):
            out += ["--bind", path, path]
        for path in freeze:
            out += ["--ro-bind", path, path]
        for path in hide:
            if os.path.isdir(path):
                # Harbor's own program can be in there (the archive for one person): it is put
                # back read-only, in a folder that can be walked through and not listed.
                back = [each for each in sorted(policy["give"]) if _inside(each, path) and each != path]
                out += ["--perms", "0111" if back else "0000", "--tmpfs", path]
                for each in back:
                    out += ["--ro-bind", each, each]
                out += ["--remount-ro", path]
            elif os.path.lexists(path):
                out += ["--ro-bind", "/dev/null", path]
    else:
        out += ["--tmpfs", "/"]
        for path in SYSTEM:
            if os.path.islink(path):
                out += ["--symlink", os.readlink(path), path]
            elif os.path.exists(path):
                out += ["--ro-bind", path, path]
        out += ["--dev", "/dev", "--proc", "/proc", "--perms", "1777", "--tmpfs", "/tmp"]
        for path in sorted(policy["read"]):
            for each in carve(path, hide):
                out += ["--ro-bind", each, each]
        for path in sorted(policy["write"]):
            for each in carve(path, [*hide, *freeze]):
                out += ["--bind", each, each]
            for each in freeze:          # readable, though inside a folder that may be written
                if _inside(each, path):
                    for piece in carve(each, hide):
                        out += ["--ro-bind", piece, piece]
        for path in sorted(policy["give"]):
            out += ["--ro-bind", path, path]
        for path in sorted(policy["work"]):
            out += ["--bind", path, path]
    if policy["net"] != "none":
        for path in _RESOLVERS:
            out += ["--ro-bind-try", path, path]
    if policy["view"] == "empty":
        # The folders between the pieces are made of memory. Read-only, so a file written
        # beside a piece fails loudly instead of vanishing with the run.
        out += ["--remount-ro", "/"]
    return [*out, "--chdir", policy["cwd"], "--", *inner]


# --- the last step, inside --------------------------------------------------------------------

def _landlock_files(rules: _Landlock, policy: dict) -> None:
    hide, freeze = policy["hide"], policy["freeze"]
    read, write = [*SYSTEM, *policy["read"], *policy["write"]], policy["write"]
    if policy["view"] == "host":
        # What the command could write anyway it still may: the file permissions hold too.
        write = [f"/{name}" for name in sorted(os.listdir("/")) if name not in ("run", "dev", "proc", "sys")]
        read = [*write, "/run/media", "/sys"]
        if policy["names"]:
            rules.allow_path("/", _FS["read_dir"])
    for path in (*read, "/proc", *(_RESOLVERS if policy["net"] != "none" else ())):
        for each in carve(path, hide):
            rules.allow_path(each, _FS_READ)
    for path in write:
        for each in carve(path, [*hide, *freeze]):
            rules.allow_path(each, _FS_READ | _FS_WRITE)
    for path in policy["give"]:
        rules.allow_path(path, _FS_READ)
    for path in policy["work"]:
        rules.allow_path(path, _FS_READ | _FS_WRITE)
    for path in _DEVICES:
        rules.allow_path(path, _FS["read_file"] | _FS["write_file"] | _FS["ioctl_dev"])


def confine(policy: dict) -> None:
    bwrap, net = policy["form"] == "bwrap", policy["net"]
    _prctl(_PR_SET_NO_NEW_PRIVS, 1)
    if not bwrap or net != "none":
        rules = _Landlock(files=not bwrap, ports=net != "none")
        if not bwrap:
            _landlock_files(rules, policy)
        if net == "only":
            rules.allow_ports(policy["ports"], _NET_CONNECT)
        elif net == "except":
            # Landlock can only allow, so "all but Harbor's" is every other port by number.
            # Port 0 in bind means "any free one", which can't be one already in use.
            shut = set(policy["ports"])
            rules.allow_ports([0], _NET_BIND)
            rules.allow_ports((p for p in range(1, 65536) if p not in shut), _NET_BIND | _NET_CONNECT)
        rules.enforce()
    apply_seccomp(network=net != "none", bwrap=bwrap)


def _limits(policy: dict) -> None:
    """The limits that need nobody's help. Memory counts for each process here; with
    `scope`, systemd holds all of them together to the same figure as well."""
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    for limit, value in ((resource.RLIMIT_CPU, policy["cpu"]), (resource.RLIMIT_DATA, policy["memory"] << 20)):
        if value:
            hard = resource.getrlimit(limit)[1]
            value = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(limit, (value, value))


def _refuse(error) -> None:
    print(f"harbor-jail: {error}", file=sys.stderr, flush=True)


# Linux's own numbers (include/uapi/linux/fcntl.h), for interpreters built without them,
# such as the packaged one. Kept apart from the service's: this file imports nothing of Harbor's.
F_ADD_SEALS = getattr(fcntl, "F_ADD_SEALS", 1024 + 9)
F_GET_SEALS = getattr(fcntl, "F_GET_SEALS", 1024 + 10)
SEALED = (getattr(fcntl, "F_SEAL_WRITE", 0x8) | getattr(fcntl, "F_SEAL_GROW", 0x4)
          | getattr(fcntl, "F_SEAL_SHRINK", 0x2) | getattr(fcntl, "F_SEAL_SEAL", 0x1))


def _say_started() -> None:
    """Raises when the caller has sealed the report: it gave up, so nothing may start now."""
    os.write(REPORT, b"started\n")
    fcntl.fcntl(REPORT, F_ADD_SEALS, SEALED)
    os.close(REPORT)


def _run_inside(policy: dict, argv: list[str]) -> None:
    for name in _SESSION:
        os.environ.pop(name, None)
    os.close(ORDER)
    confine(policy)
    _say_started()
    try:
        os.execvp(argv[0], argv)
    except FileNotFoundError:
        print(f"harbor-jail: {argv[0]} is not installed", file=sys.stderr, flush=True)
        os._exit(127)
    except OSError as error:
        print(f"harbor-jail: {argv[0]}: {os.strerror(error.errno or 0)}", file=sys.stderr, flush=True)
        os._exit(126)


def _code(status: int) -> int:
    return 128 + os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)


def _supervise(policy: dict, argv: list[str]) -> int:
    """The landlock form's parents. There is no process namespace to end everything at once,
    so a keeper adopts what the command leaves behind and kills it when the command is done.
    The keeper is in a session of its own and hears when this process ends, so it does the
    same when a caller kills this process or its whole group at a time limit."""
    me = os.getpid()
    keeper = os.fork()
    if keeper == 0:
        code = REFUSED
        try:
            code = _keep(policy, argv, me)
        except BaseException as error:  # noqa: BLE001 - never return into the parent's code
            _refuse(error)
        os._exit(code)
    os.close(REPORT)
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, lambda *_: os.kill(keeper, signal.SIGTERM))
    return _code(os.waitpid(keeper, 0)[1])


def _keep(policy: dict, argv: list[str], parent: int) -> int:
    os.setsid()
    _prctl(_PR_SET_CHILD_SUBREAPER, 1)

    def stop(*_):
        _end_the_rest()
        os._exit(128 + signal.SIGKILL)
    signal.signal(signal.SIGTERM, stop)
    _prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)
    if os.getppid() != parent:
        return REFUSED
    keeper = os.getpid()
    child = os.fork()
    if child == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            _prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
            if os.getppid() != keeper:
                os._exit(REFUSED)
            os.chdir(policy["cwd"])
            _run_inside(policy, argv)
        except BaseException as error:  # noqa: BLE001
            _refuse(error)
        os._exit(REFUSED)
    os.close(REPORT)
    while True:
        pid, status = os.waitpid(-1, 0)
        if pid == child:
            break
    _end_the_rest()
    return _code(status)


def _children() -> list[int]:
    me, found = os.getpid(), []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", "rb") as handle:
                    # pid (program name) state parent ...; the name may hold spaces and brackets.
                    if int(handle.read().rpartition(b")")[2].split()[1]) == me:
                        found.append(int(name))
            except (OSError, ValueError, IndexError):
                continue
    return found


def _end_the_rest() -> None:
    """Kill every process left over, until none is. Each round can find new ones: the
    orphans of those just killed come to this process."""
    while True:
        for pid in _children():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            return


def _take(given: list[str]) -> None:
    """The caller's two files, put where every later step finds them. Nothing else it had
    open goes further."""
    order, report = (fcntl.fcntl(int(number), fcntl.F_DUPFD, 10) for number in given)
    os.dup2(order, ORDER)
    os.dup2(report, REPORT)


def _sealed(number: int) -> bool:
    """Whether nobody can change this open file any more."""
    try:
        return fcntl.fcntl(number, F_GET_SEALS) & SEALED == SEALED
    except OSError:
        return False


def _order() -> tuple[dict, list[str]]:
    if not _sealed(ORDER):
        raise Refused("what to run could still be changed")
    size = os.fstat(ORDER).st_size
    text = b""
    while len(text) < size and (more := os.pread(ORDER, size - len(text), len(text))):
        text += more
    try:
        order = json.loads(text)
        policy, argv = order["policy"], order["argv"]
    except (ValueError, KeyError, TypeError):
        raise Refused("what to run is not readable") from None
    if not isinstance(argv, list) or not argv or not all(isinstance(each, str) and "\0" not in each for each in argv):
        raise Refused("the command is malformed")
    return _policy(json.dumps(policy)), argv


def scope_argv(policy: dict, script: int) -> list[str]:
    """systemd-run only moves itself into a limited group, then becomes the command. From v258
    it expands $ in the command it is given, and its journal entry is that command unless it
    is told another, so both are fixed here and `script`, an open file, says what comes next."""
    command = [SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--description=Harbor: one sandboxed program",
               "-p", "MemorySwapMax=0"]
    command += ["-p", f"MemoryMax={policy['memory']:d}M"] if policy["memory"] else []
    command += ["-p", f"TasksMax={policy['tasks']:d}"] if policy["tasks"] else []
    return [*command, "--", "/bin/sh", f"/proc/self/fd/{script:d}"]


def _into_a_scope(policy: dict, again: list[str]) -> None:
    script = os.memfd_create("harbor-next", 0)
    os.write(script, ("exec " + shlex.join([*again, "--in-scope"]) + "\n").encode("utf-8", "surrogateescape"))
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    command = scope_argv(policy, script)
    os.set_inheritable(script, True)
    os.execv(command[0], command)


def main(args: list[str]) -> int:
    stage, given = args[:1], args[1:]
    if stage == ["--start"] and len(given) == 2:
        _take(given)
    elif stage not in (["--in-scope"], ["--inside"]) or given:
        raise Refused("usage: harbor_jail.py --start ORDER REPORT")
    os.closerange(REPORT + 1, 1 << 20)
    if not sys.platform.startswith("linux"):
        raise Refused("this is not Linux")
    policy, argv = _order()
    if stage == ["--inside"]:
        _run_inside(policy, argv)
    again = [policy["python"], "-I", "-S", os.path.abspath(__file__)]
    if policy["scope"] and stage == ["--start"]:
        _into_a_scope(policy, again)
    _limits(policy)
    if policy["form"] == "landlock":
        return _supervise(policy, argv)
    for name in _SESSION:
        os.environ.pop(name, None)
    command = bwrap_argv(policy, [*again, "--inside"])
    os.execv(command[0], command)
    return REFUSED


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Refused as refusal:
        _refuse(refusal)
    except OSError as refusal:
        _refuse(os.strerror(refusal.errno or 0))
    raise SystemExit(REFUSED)

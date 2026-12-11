"""Harbor's encrypted vault on Linux (docs/linux/vault.md).

When it is on, ~/.moe is the mount point of a gocryptfs folder: AES-256-GCM, through FUSE,
with no root. Harbor mounts it at launch, before anything reads ~/.moe, and unmounts it at
quit, after the service has stopped. The rules are the Mac's (docs/vault.md): every step is
recorded on disk before it is taken, a crash anywhere returns to the last whole copy, and
no copy is deleted until another one has been checked file by file.

One key. Harbor makes 256 random bits, kept in the password store (service.linux.secrets)
as 64 hex digits. They are the gocryptfs master key, and also the password in front of it.
So the recovery key, which is the same digits, opens the files even when gocryptfs.conf
and the password store are both gone. `gocryptfs -init -masterkey=...` is not used:
before 2.5 it accepts the option and quietly makes a random key instead. `-passwd
-masterkey=stdin` sets the key on every 2.x, and turning on proves it: the copy is checked
through a mount made from the key alone, before the plain files are erased.

The key goes to gocryptfs on standard input and nowhere else: never in an argument, the
environment, a file, a log or an error. Standard input is also the one descriptor its
background process is sure to be handed.

Standard library only at import, and no file is touched: the launcher runs this before the
service (`python -m service.linux.vault`), and service/vault.py asks it one question.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import secrets as _random
import signal
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from service import hostplatform
from service import vault as shared

SERVICE, ACCOUNT, LABEL = "com.harbor.assistant.vault", "vault-key-v1", "Harbor vault key"
MARKER = shared.MARKER
SELF_TEST = ".harbor-vault-self-test"
# Harbor's own two entries at the top of the vault: never part of what is moved or compared.
HOUSEKEEPING = frozenset({MARKER, SELF_TEST})
MODELS = "engine/models"
MARGIN = 512 * 1024 * 1024
CONF = "gocryptfs.conf"
# What `gocryptfs -init` chooses by default, which is also what a mount from the master key
# alone assumes. A vault made with anything else could not be opened without gocryptfs.conf.
FORMAT = frozenset({"HKDF", "GCMIV128", "DirIV", "EMENames", "LongNames", "Raw64"})
WRONG_PASSWORD = 12     # gocryptfs's exit status for it
PROGRAM_DIRS = ("/run/wrappers/bin", "/usr/bin", "/bin", "/usr/local/bin", "/run/current-system/sw/bin")
UNMOUNT_TRIES, UNMOUNT_WAIT = 10, 0.5
LOCK_TRIES = 10         # times UNMOUNT_WAIT: how long one Harbor waits for another to finish
# What Harbor writes in ~/.moe must go in as real folders: through a link it would go on
# landing in plain files outside. Parents first, so nothing is looked up through a link.
LINKS_REFUSED = ("engine", "logs", "run", "engine/base", "engine/home", "engine/tmp", "engine/engine.log",
                 "engine/base/cache", "engine/base/logs")
# Where a process stopped by force leaves its sockets. They hold no data.
STALE_SOCKETS = ("engine/tmp", "run")


class VaultError(Exception):
    """str() is what a person should read: whole sentences, with no key in them."""

    def __init__(self, message: str, code: str = "unavailable"):
        super().__init__(message)
        self.code = code

    @property
    def recovery_helps(self) -> bool:
        """The recovery key can open the vault after this."""
        return self.code in ("key_missing", "key_unreadable", "wrong_key")


KEY_MISSING = "The key to Harbor's encrypted vault isn't among your saved passwords."
WRONG_KEY = "That key doesn't open Harbor's vault."
STRAY = "Files appeared in ~/.moe while the vault was locked. Harbor left them untouched."
STILL_WORKING = ("Harbor is still opening or closing its vault. With a lot of data that can take minutes. Try again "
                 "in a moment.")
BAD_RECORD = "Harbor's vault record can't be read."
OTHER_MOUNT = "Something else is mounted on ~/.moe, so Harbor can't open its vault there."
BUSY_OFF = "Something is still using ~/.moe, so Harbor couldn't close its vault. Quit it, and turn the vault off again."
BUSY_HALF = ("Harbor couldn't close a vault it hadn't finished making. Close anything that uses ~/.moe, and open "
             "Harbor again.")
STAYED_OPEN = ("Harbor's vault stayed open after Harbor last quit, because something still used ~/.moe. It closes "
               "when you log out.")
TURNED_ON_ANYWAY = ("Harbor's vault is on. Turning it on was interrupted, and the unencrypted copy of your data it "
                    "was putting back was gone. The copy in the vault had been checked file by file, so it holds your "
                    "data, but not the models, which were in the other one. Choose Recovery Key to write down its recovery key.")
SWAPPED_COPY = ("Harbor's vault is still on. Turning it off was interrupted, and the plain copy Harbor had checked was "
                "moved or replaced, so your data stays in the vault.")
UNRECORDED = ("Harbor's vault is off and your data is back in ~/.moe, but Harbor couldn't record that. Free some disk "
              "space, and open Harbor again.")
UNSAVED = ("The recovery key opened the vault, but Harbor couldn't save the key with your passwords. Harbor will ask "
           "for it again next time.")


def not_ours(path: Path) -> str:
    return (f"Harbor can't tell whether it made the folder at {path}, so it left it untouched. Check it, and delete it "
            "yourself if you don't need it.")


# --- where things are -------------------------------------------------------------------

class Layout:
    def __init__(self, home: Path, support: Path):
        self.home = home            # ~/.moe, the mount point
        self.support = support      # ~/.local/share/harbor/vault
        self.engine = support.parent / "engine"     # whose models/ holds the models while the vault is on
        self.cipher = support / "cipher"
        # The encrypted copy of a turn-on being undone, renamed before it is deleted: never whole.
        self.doomed = support / "cipher-being-deleted"
        self.state = support / "vault.json"
        self.turn_on = support / "enable-requested"
        self.turn_off = support / "disable-requested"
        # Left when a turn-off couldn't remove the old key: the next turn-on never reuses one.
        self.fresh_key = support / "new-key-required"
        self.problem = support / "last-problem.txt"
        self.lock = support / "lock"
        self.staging = home.parent / shared.PLAIN_COPY                  # the plain folder while it moves in
        self.returning = home.parent / shared.PLAIN_COPY_RETURNING      # the plain copy while it moves out

    @classmethod
    def standard(cls, user_home: Path | None = None) -> "Layout":
        user_home = Path(user_home) if user_home else Path.home()
        return cls(user_home / ".moe", shared.support_dir(user_home))


# --- the mount table --------------------------------------------------------------------

@dataclass(frozen=True)
class Mount:
    point: str
    kind: str
    source: str


def _unescape(text: bytes) -> str:
    return os.fsdecode(re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8) & 0xFF]), text))


def read_mounts(mountinfo: Path) -> list[Mount]:
    """Every mount this process sees, in the order the kernel lists them (proc(5))."""
    found = []
    for line in Path(mountinfo).read_bytes().splitlines():
        before, _, after = line.partition(b" - ")
        left, right = before.split(b" "), after.split(b" ")
        if len(left) >= 5 and len(right) >= 2:
            found.append(Mount(_unescape(left[4]), _unescape(right[0]), _unescape(right[1])))
    return found


MOUNTINFO = Path("/proc/self/mountinfo")


def vault_mount(home: Path, cipher: Path, mountinfo: Path | None = None) -> str:
    """"none", "vault" or "other": what is mounted on exactly `home`. "vault" only for a
    gocryptfs mount whose source is `cipher`; the topmost one counts. This does not touch
    `home` itself, so a dead mount can't make it fail or hang."""
    # The kernel gives real paths. `home` itself is never resolved: a link there is no mount.
    point = os.path.join(os.path.realpath(home.parent), home.name)
    top = None
    for mount in read_mounts(mountinfo or MOUNTINFO):
        if mount.point == point:
            top = mount
    if top is None:
        return "none"
    sources = {str(cipher), os.path.realpath(cipher)}
    return "vault" if top.kind == "fuse.gocryptfs" and top.source in sources else "other"


def ask(home: Path) -> None:
    """Raises if what is mounted on `home` doesn't answer. stat() and lstat() don't tell: for a
    moment after gocryptfs has died, the kernel still answers them from memory. It never keeps
    the answer to statvfs, so that one has to come from gocryptfs."""
    os.statvfs(home)


def is_open(home: Path, cipher: Path, mountinfo: Path | None = None) -> bool:
    """service/vault.is_unlocked's question: our own vault is mounted on ~/.moe, answers,
    and carries its marker. A marker in a plain folder is not enough."""
    try:
        if vault_mount(home, cipher, mountinfo) != "vault":
            return False
        ask(home)
        return stat.S_ISREG(os.lstat(home / MARKER).st_mode)
    except OSError:
        return False


# --- running gocryptfs and fusermount3 ----------------------------------------------------

class Runner:
    """Runs a program with nothing of ours around it: its own short environment, "/" as its
    folder, no inherited descriptor, and its output thrown away unless asked for. gocryptfs
    leaves a background process holding whatever it was given, so a mount's output is never
    read through a pipe, which might then never end."""

    def find(self, name: str) -> str | None:
        for folder in PROGRAM_DIRS:
            path = os.path.join(folder, name)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
        return None

    def run(self, argv: list[str], stdin: bytes | None = None, *, timeout: float = 120,
            want_output: bool = False) -> tuple[int, str]:
        """(exit status, output if wanted). -1 when it could not run or took too long."""
        try:
            child = subprocess.Popen(
                argv, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE if want_output else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env={"PATH": ":".join(PROGRAM_DIRS), "LANG": "C.UTF-8"}, cwd="/", close_fds=True,
                start_new_session=True)
        except OSError:
            return -1, ""
        try:
            out, _ = child.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(child.pid, signal.SIGKILL)
            child.wait()
            return -1, ""
        return child.returncode, (out or b"").decode("utf-8", "replace")


# --- files ----------------------------------------------------------------------------------

class Files:
    """Every change the vault makes to the disk, one method each, so a test can stop at any
    of them. No method follows a link in the last part of a path."""

    def free(self, path: Path) -> int:
        info = os.statvfs(path)
        return info.f_bavail * info.f_frsize

    def mkdir(self, path: Path) -> None:
        os.mkdir(path, 0o700)

    def rename(self, source: Path, target: Path) -> None:
        os.rename(source, target)

    def unlink(self, name, dir_fd: int | None = None) -> None:
        os.unlink(name, dir_fd=dir_fd)

    def rmdir(self, name, dir_fd: int | None = None) -> None:
        os.rmdir(name, dir_fd=dir_fd)

    def write_new(self, path: Path, data: bytes) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())

    def symlink(self, target: str, path: Path) -> None:
        os.symlink(target, path)

    def copy_file(self, source: Path, target: Path) -> None:
        with _open_file(source) as data:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            with os.fdopen(fd, "wb") as out:
                while chunk := data.read(1 << 20):
                    out.write(chunk)

    def set_details(self, path: Path, info: os.stat_result) -> None:
        if not stat.S_ISLNK(info.st_mode):
            os.chmod(path, stat.S_IMODE(info.st_mode))
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns), follow_symlinks=False)

    def fsync(self, path: Path) -> None:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def sync(self) -> None:
        os.sync()


def _open_file(path: Path):
    """A regular file for reading. Never a link, and never a pipe that would wait."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "Not a regular file")
    return os.fdopen(fd, "rb")


def present(path: Path) -> bool:
    """Whether anything is there, a link included. Only a clear "no" is no: os.path.lexists
    also says so when the disk couldn't answer."""
    try:
        os.lstat(path)
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False


def folder_inode(path: Path) -> int | None:
    """A real folder's inode number, which a rename keeps. None for anything else."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return info.st_ino if stat.S_ISDIR(info.st_mode) else None


def holds_anything(path: Path) -> bool:
    """Whether a folder has anything in it. What is there but isn't a real folder counts as full."""
    if folder_inode(path) is None:
        return present(path)
    with os.scandir(path) as entries:
        return any(True for _ in entries)


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with _open_file(path) as data:
        while chunk := data.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def list_tree(root: Path, skip: frozenset[str] | set[str] = frozenset()) -> dict[str, os.stat_result]:
    """Every folder, link and file under `root`, by its path from it, parents first. Refuses
    what can't be copied (a pipe, socket or device) and another disk mounted inside, by name.
    Entries in `skip` (paths from `root`) are left out, unopened."""
    found: dict[str, os.stat_result] = {}
    device = os.lstat(root).st_dev
    waiting = [""]
    while waiting:
        folder = waiting.pop()
        try:
            names = sorted(os.listdir(root / folder))
        except PermissionError:
            raise VaultError(f"Harbor can't read ~/.moe/{folder}.") from None
        for name in names:
            path = f"{folder}/{name}" if folder else name
            if path in skip:
                continue
            info = os.lstat(root / path)
            if stat.S_ISDIR(info.st_mode):
                if info.st_dev != device:
                    raise VaultError(f"~/.moe/{path} is on another disk, so the vault can't hold it. Move it "
                                     "somewhere else, and try again.")
                waiting.append(path)
            elif not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                raise VaultError(f"~/.moe/{path} is a pipe, socket or device, which the vault can't move. Quit what "
                                 "made it, remove it, and try again.")
            found[path] = info
    return found


def _room(tree: dict[str, os.stat_result]) -> int:
    """What a second copy takes: the files, 2 in 100 more for encryption, and a little for
    each entry."""
    size = sum(info.st_size for info in tree.values() if stat.S_ISREG(info.st_mode))
    return size + size // 50 + 8192 * len(tree)


# --- the key ------------------------------------------------------------------------------------

_HEX = re.compile(r"[0-9a-f]{64}")


def new_key() -> str:
    return _random.token_hex(32)


def recovery_form(key: str) -> str:
    """The key as a person writes it down: 16 groups of four."""
    return "-".join(key.upper()[i:i + 4] for i in range(0, 64, 4))


def parse_recovery(text: str) -> str | None:
    """A typed recovery key back to the key. Case, spaces and dashes don't matter."""
    key = re.sub(r"[\s-]", "", text).lower()
    return key if _HEX.fullmatch(key) else None


class Keys:
    """The vault's one entry in the password store. `store` is service.linux.secrets, or a
    stand-in with its get, set, delete and SecretsError."""

    def __init__(self, store=None, *, prompt: bool = False):
        self._store = store
        self._options = {"prompt": True} if prompt else {}      # may show the unlock dialog

    @property
    def store(self):
        if self._store is None:
            from service.linux import secrets
            self._store = secrets
        return self._store

    def load(self) -> str | None:
        """The key, or None when there is none. What can't be read, or isn't a key, raises."""
        try:
            value = self.store.get(SERVICE, ACCOUNT, **self._options)
        except self.store.SecretsError as error:
            raise VaultError(str(error), "key_unreadable") from None
        if value is not None and not _HEX.fullmatch(value):
            raise VaultError("What is saved as the vault's key isn't one.", "key_unreadable")
        return value

    def save(self, key: str) -> None:
        try:
            self.store.set(SERVICE, ACCOUNT, key, LABEL, **self._options)
        except self.store.SecretsError as error:
            raise VaultError(str(error), "key_unreadable") from None

    def needs(self) -> str | None:
        """What must be unlocked before the key can be read or saved: "passphrase" for Harbor's
        own password file, "keyring" for the desktop's, None when neither is known to be locked."""
        try:
            state = self.store.status(fresh=True)
            if state["state"] != "locked":
                return None
            return "passphrase" if state["backend"] == "file" else "keyring"
        except Exception:  # noqa: BLE001 - a hint for the launcher, never a reason to stop
            return None

    def remove(self) -> None:
        try:
            self.store.delete(SERVICE, ACCOUNT, **self._options)
        except self.store.SecretsError as error:
            raise VaultError(str(error), "key_unreadable") from None


def plain_words(error: BaseException) -> str:
    """An error as whole sentences, without the paths and numbers the system adds."""
    text = str(error) if isinstance(error, VaultError) else (getattr(error, "strerror", None) or "")
    text = text.strip() or "Something went wrong"
    return text if text[-1] in ".!?" else text + "."


# --- is it possible here ----------------------------------------------------------------------------

def availability(*, runner: Runner | None = None, store=None, user_home: Path | None = None, environ=None,
                 fuse: Path = Path("/dev/fuse"), mountinfo: Path = MOUNTINFO,
                 ask_store: bool = True) -> tuple[bool, str]:
    """Whether this computer can have a vault, and one sentence saying so or why not. For
    settings and `harbor doctor`. Never raises and never shows a dialog."""
    runner, environ = runner or Runner(), os.environ if environ is None else environ
    advice = "; encrypting your disk or home folder protects the same files"
    if environ.get("HARBOR_HOME"):
        return False, "The vault isn't available while HARBOR_HOME puts Harbor's data in another folder."
    program = runner.find("gocryptfs")
    if program is None:
        return False, f"The vault needs the “gocryptfs” package, which isn't installed{advice}."
    version = re.search(r"gocryptfs\s+v?(\d+)\.", runner.run([program, "-version"], timeout=10, want_output=True)[1])
    if version and int(version[1]) < 2:
        return False, "The vault needs gocryptfs 2 or later, and this computer has an older one."
    if runner.find("fusermount3") is None:
        return False, f"The vault needs the “fuse3” package, which isn't installed{advice}."
    try:
        os.close(os.open(fuse, os.O_RDWR | os.O_CLOEXEC))
    except OSError:
        return False, f"The vault needs /dev/fuse, which Harbor can't use here{advice}."
    if ask_store:
        try:
            if store is None:
                from service.linux import secrets as store
            state = store.status()["state"]
        except Exception:  # noqa: BLE001 - settings must get an answer, whatever the store does
            state = "unavailable"
        if state == "locked":
            return False, "The vault's key is kept with your saved passwords, which are locked right now."
        if state != "ready":
            return False, "The vault needs somewhere safe to keep its key, so set up saved passwords first."
    if _home_is_encrypted(Path(user_home) if user_home else Path.home(), mountinfo):
        return True, ("The vault can be used here, but your home folder is already encrypted by the system whenever "
                      "you are logged out.")
    return True, "The vault can be used here."


def _home_is_encrypted(user_home: Path, mountinfo: Path) -> bool:
    """systemd-homed's own disk image on the home folder: a mapped device named home-<user>."""
    with contextlib.suppress(OSError):
        here = os.path.realpath(user_home)
        return any(m.point == here and m.source.startswith("/dev/mapper/home-") for m in read_mounts(mountinfo))
    return False


def _proc_text(path: Path) -> str:
    try:
        return path.read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def open_users(folder: Path, proc: Path = Path("/proc")) -> str | None:
    """The name of a program of this person's that has something in `folder` open, or works
    in it, else None. The folder is about to be renamed under it, and what it wrote after
    the copy would be lost with the old one."""
    inside = os.path.realpath(folder)

    def within(link: Path) -> bool:
        try:
            target = os.readlink(link)
        except OSError:
            return False
        return target == inside or target.startswith(inside + "/")

    try:
        numbers = [name for name in os.listdir(proc) if name.isdigit() and int(name) != os.getpid()]
    except OSError:
        return None
    for number in numbers:
        process = proc / number
        owner = re.search(r"^Uid:\s+(\d+)", _proc_text(process / "status"), re.M)
        if owner is None or int(owner[1]) != os.getuid():
            continue
        try:
            links = [process / "fd" / n for n in os.listdir(process / "fd")]
        except PermissionError:
            # A process that has closed itself to inspection, as Harbor's service may.
            if "service.main:app" in _proc_text(process / "cmdline"):
                return "Harbor's service"
            links = []
        except OSError:
            continue        # it ended
        if any(within(link) for link in (process / "cwd", *links)):
            return f"“{_proc_text(process / 'comm') or 'A program'}”"
    return None


def still_running(cipher: Path, proc: Path = Path("/proc")) -> bool:
    """Whether a gocryptfs for this folder is running."""
    with contextlib.suppress(OSError):
        for name in os.listdir(proc):
            words = _proc_text(proc / name / "cmdline") if name.isdigit() else ""
            if "gocryptfs" in words.split(" ")[0] and f" {cipher} " in f"{words} ":
                return True
    return False


# --- the vault -----------------------------------------------------------------------------------------

@dataclass
class Vault:
    layout: Layout
    keys: Keys
    runner: Runner = field(default_factory=Runner)
    files: Files = field(default_factory=Files)
    sleep: Callable[[float], None] = time.sleep
    mountinfo: Path = MOUNTINFO
    users: Callable[[Path], "str | None"] = open_users
    running: Callable[[Path], bool] = still_running
    available: "Callable[[], tuple[bool, str]] | None" = None
    applies: Callable[[], bool] = shared.applies
    # (what is being done, files done, files in all); 0 of 0 when there is nothing to count.
    progress: Callable[[str, int, int], None] = lambda step, done, total: None

    @classmethod
    def standard(cls, *, prompt: bool = False) -> "Vault":
        return cls(Layout.standard(), Keys(prompt=prompt))

    # -- the record ----------------------------------------------------------------------------

    def read(self) -> dict | None:
        """The record, None with the vault off. Raises for one that can't be read or that
        isn't about this ~/.moe: never taken for "off"."""
        try:
            with _open_file(self.layout.state) as source:
                record = json.loads(source.read(1 << 16))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            raise VaultError(BAD_RECORD, "record") from None
        if (not isinstance(record, dict) or record.get("schema_version") != shared.SCHEMA_VERSION
                or record.get("state") not in tuple(shared._STATES)
                or record.get("mountpoint") != str(self.layout.home)):
            raise VaultError(BAD_RECORD, "record")
        return record

    def _state(self) -> str | None:
        record = self.read()
        return record["state"] if record else None

    def _write(self, record: dict) -> None:
        """In one rename, and on the disk before this returns."""
        self._make_support()
        record = {key: value for key, value in record.items() if value is not None}
        self._replace(self.layout.state, json.dumps(record, sort_keys=True).encode())

    def _replace(self, path: Path, data: bytes) -> None:
        temporary = path.with_name(f".{path.name}.tmp")
        if present(temporary):
            self.files.unlink(temporary)
        self.files.write_new(temporary, data)
        self.files.rename(temporary, path)
        self.files.fsync(path.parent)

    def _forget_record(self) -> None:
        if present(self.layout.state):
            self.files.unlink(self.layout.state)
            self.files.fsync(self.layout.support)

    def _make(self, folder: Path) -> None:
        """A folder and the ones above it, each 0700 when made here."""
        missing = []
        while not present(folder):
            missing.append(folder)
            folder = folder.parent
        for path in reversed(missing):
            self.files.mkdir(path)
            self.files.fsync(path.parent)

    def _make_support(self) -> None:
        self._make(self.layout.support)
        info = os.lstat(self.layout.support)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise VaultError(f"{self.layout.support} isn't a folder of yours, so Harbor won't keep its vault there.")
        if info.st_mode & 0o077:
            os.chmod(self.layout.support, 0o700)

    @contextlib.contextmanager
    def _alone(self) -> Iterator[None]:
        """One Harbor at a time: two must never move the same data."""
        self._make_support()
        fd = os.open(self.layout.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            for _ in range(LOCK_TRIES):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    self.sleep(UNMOUNT_WAIT)
            else:
                raise VaultError(STILL_WORKING, "busy")
            yield
        finally:
            os.close(fd)

    # -- what settings shows ----------------------------------------------------------------------

    def last_problem(self) -> str | None:
        with contextlib.suppress(OSError, ValueError):
            with _open_file(self.layout.problem) as source:
                return source.read(8192).decode("utf-8") or None
        return None

    def note(self, problem: str | None) -> None:
        """What the next look at settings says, until None. A note that can't be kept stops nothing."""
        with contextlib.suppress(OSError, VaultError):
            if problem:
                self._make_support()
                self._replace(self.layout.problem, problem.encode())
            elif present(self.layout.problem):
                self.files.unlink(self.layout.problem)

    def status(self) -> dict:
        """For settings and the launcher. Holds no key. `state` is the record's, so a vault that
        is on says "active" while it is locked too; anything but "off" means that ~/.moe may be
        a bare mount point, and nothing may be put there before `open`. `models` is where the
        models are. `pending` is a request waiting for the person's yes at the next launch."""
        record = self.read() if self.applies() else None
        state = record["state"] if record else "off"
        is_on = state == "active"
        opened = is_on and self.is_unlocked()
        copy = next((p for p in (self.layout.staging, self.layout.returning) if is_on and present(p)), None)
        waiting = bool(is_on and record.get("erase_pending"))
        problem = self.last_problem()
        if copy and not waiting:
            problem = not_ours(copy)
        elif self.applies() and not record and present(self.layout.cipher):
            problem = (f"A vault Harbor has no record of is at {self.layout.cipher}, so Harbor won't turn the vault on "
                       "over it. If it holds nothing you need, delete it.")
        pending = "on" if present(self.layout.turn_on) else "off" if present(self.layout.turn_off) else None
        models = self.layout.home / MODELS
        if is_on:
            models = Path(record.get("engine") or self.layout.engine) / "models"
        return {"state": state, "open": opened, "problem": problem, "models": str(models), "pending": pending,
                "can_turn_on": self.applies() and not record and not present(self.layout.cipher),
                "can_turn_off": bool(opened and not waiting and not copy and not present(self.layout.turn_off))}

    def request(self, *, on: bool) -> None:
        """Settings asks; the next launch shows it to the person and does it on their yes
        (prepare), before the service starts. Asking for what is already so only takes back a
        request for the opposite."""
        self._make_support()
        path, opposite = self.layout.turn_on, self.layout.turn_off
        if not on:
            path, opposite = opposite, path
        if present(opposite):
            self.files.unlink(opposite)
        if self._state() in ("active",) if on else self._state() in (None, "off"):
            return
        if not present(path):
            self.files.write_new(path, b"")

    def decline(self) -> None:
        """The person said no in the window: a request waiting goes, and nothing else changes."""
        for path in (self.layout.turn_on, self.layout.turn_off):
            if present(path):
                self.files.unlink(path)

    def recovery_key(self) -> str:
        """To show the person. Never for a log or a command's output."""
        key = self.keys.load()
        if key is None:
            raise VaultError(KEY_MISSING, "key_missing")
        return recovery_form(key)

    # -- the mount -----------------------------------------------------------------------------------

    def mounted(self) -> str:
        """"none", "vault", "other", or "dead": ours, with its process gone, so that every use
        of it fails with "transport endpoint is not connected"."""
        found = vault_mount(self.layout.home, self.layout.cipher, self.mountinfo)
        if found == "vault":
            try:
                ask(self.layout.home)
            except OSError as error:
                # Aborted: it died while this question was waiting for it.
                if error.errno in (errno.ENOTCONN, errno.ECONNABORTED):
                    return "dead"
                raise
        return found

    def is_unlocked(self) -> bool:
        return self.mounted() == "vault" and self._marker() is not None

    def _marker(self) -> str | None:
        """The vault's own identity, written when it was made."""
        with contextlib.suppress(OSError, ValueError):
            with _open_file(self.layout.home / MARKER) as source:
                return source.read(256).decode("ascii")
        return None

    def _unmount(self) -> bool:
        """Never forced, and tried again while something is busy with it. The one lazy unmount
        is of a mount whose process has gone: nothing can be reading or writing through that."""
        tool = self.runner.find("fusermount3")
        for attempt in range(UNMOUNT_TRIES):
            found = self.mounted()
            if found == "none":
                return True
            if found == "other" or tool is None:
                return False
            if attempt:
                self.sleep(UNMOUNT_WAIT)
            self.runner.run([tool, "-u", *(["-z"] if found == "dead" else []), str(self.layout.home)], timeout=30)
        return self.mounted() == "none"

    def _mount(self, key: str, *, by_key_alone: bool = False, read_only: bool = False) -> int:
        """gocryptfs's exit status. `by_key_alone` doesn't read gocryptfs.conf at all. A wrong
        key then still mounts, and shows nothing that makes sense, so the caller must look."""
        self._check_mount_point()
        argv = [self.runner.find("gocryptfs") or "gocryptfs", "-q",
                # Its warnings can name files in the clear, and the system's log is not in the vault.
                "-nosyslog"]
        if by_key_alone:
            argv.append("-masterkey=stdin")
        if read_only:
            argv.append("-ro")
        status, _ = self.runner.run([*argv, "--", str(self.layout.cipher), str(self.layout.home)], key.encode() + b"\n")
        if status == 0 and self.mounted() != "vault":
            raise VaultError("The vault opened, but not on ~/.moe.")
        return status

    def _check_mount_point(self) -> None:
        """A real, empty folder of this person's. Anything in it was written while the vault
        was locked: never hidden under the mount, never erased."""
        home = self.layout.home
        if self.mounted() != "none":
            raise VaultError(OTHER_MOUNT)
        if not present(home):
            self.files.mkdir(home)
        elif folder_inode(home) is None or os.lstat(home).st_uid != os.getuid() or holds_anything(home):
            raise VaultError(STRAY, "stray")

    def _open(self, key: str) -> None:
        """Mounts the vault with its marker in place, or leaves it unmounted and raises."""
        if folder_inode(self.layout.cipher) is None:
            raise VaultError(f"Harbor's encrypted files aren't at {self.layout.cipher} any more. If you moved them, "
                             "put them back, and open Harbor again.")
        status = self._mount(key) if present(self.layout.cipher / CONF) else None
        if status != 0:
            # gocryptfs.conf is lost or damaged, or this isn't the key. Only the files can tell, so
            # look first with writing off: a wrong key must not write.
            alone = self._mount(key, by_key_alone=True, read_only=True)
            if alone != 0:
                ended = alone if status in (None, WRONG_PASSWORD) else status
                raise VaultError(f"The vault couldn't be opened (gocryptfs ended with {ended}).", "tool")
            right = self._marker() is not None
            if not self._unmount():
                raise VaultError(BUSY_HALF, "busy")
            if not right:
                raise VaultError(WRONG_KEY, "wrong_key")
            if self._mount(key, by_key_alone=True) != 0:
                raise VaultError("The vault couldn't be opened.", "tool")
        if self._marker() is None:
            self._unmount()
            raise VaultError("What opened on ~/.moe isn't Harbor's vault.")

    # -- launch and quit ---------------------------------------------------------------------------------

    def prepare(self, recovery: str | None = None, *, agreed: str | None = None) -> None:
        """Launch, before anything reads ~/.moe: clear a dead mount, finish or undo what a
        crash cut short, turn on if asked, open, erase a plain copy left behind, turn off if
        asked, and test what is open. Does nothing with the vault off. `recovery` is a key the
        person typed, used instead of the saved one and then saved.

        A request (status()["pending"]) is carried out only when `agreed` names it ("on" or
        "off"): the launcher showed it to the person in Harbor's window and they said yes there.
        Without that it waits, and the vault stays as it is. A file anything can write must not
        be enough to move a person's data.

        Returns only when the service may start. VaultError.recovery_helps says whether to
        offer the recovery key beside Try Again. Safe to call again after any error."""
        if not self.applies():
            return
        key = None
        if recovery is not None and (key := parse_recovery(recovery)) is None:
            raise VaultError(WRONG_KEY, "wrong_key")
        if not any(present(p) for p in (self.layout.state, self.layout.turn_on, self.layout.turn_off)):
            return      # off, and never asked for: leave no folder behind
        try:
            with self._alone():
                self._prepare(key, agreed)
        except OSError as error:
            raise VaultError(plain_words(error)) from None

    def _prepare(self, key: str | None, agreed: str | None = None) -> None:
        if self.mounted() == "dead" and not self._unmount():
            raise VaultError("Harbor's vault stopped working and couldn't be closed. Log out and in again, and open "
                             "Harbor.", "busy")
        # A launch that was killed can leave a gocryptfs behind that is about to mount. Acting
        # before it has would put the plain files back, and then have the mount cover them.
        for _ in range(UNMOUNT_TRIES * 2):
            if self.mounted() != "none" or not self.running(self.layout.cipher):
                break
            self.sleep(UNMOUNT_WAIT)
        else:
            raise VaultError("Harbor's vault is still opening or closing. Try again in a moment.", "busy")
        state = self._state()
        if state == "migrating":
            try:
                self._roll_back()
            except OSError as error:
                if error.errno == errno.ENOSPC:
                    raise VaultError(self._full_disk()) from None
                raise
        elif state == "disabling":
            self._resume_turn_off()
        if self._state() == "off":
            self._clean_up_after_turn_off()
        # Without the passphrase this launch can't save a key, so the request waits for one that can.
        if agreed == "on" and present(self.layout.turn_on) and self.keys.needs() != "passphrase":
            self.files.unlink(self.layout.turn_on)
            if self.read() is None and not present(self.layout.cipher):
                self._turn_on_noting()
        self._unlock(key)
        self._erase_plain_copy()
        if agreed == "off" and present(self.layout.turn_off) and self._state() == "active":
            self.files.unlink(self.layout.turn_off)
            self._turn_off_noting(key)
        state = self._state()
        if state == "active":
            try:
                self.self_test()
            except VaultError:
                self._unmount()
                raise
        elif state in ("migrating", "disabling"):
            raise VaultError(self.last_problem() or UNRECORDED)

    def _unlock(self, typed: str | None) -> None:
        if self._state() != "active":
            return
        found = self.mounted()
        if found == "vault" and self._marker() is not None:
            return
        # Ours without its marker: a launch cut short while it was trying a key.
        if found == "other" or (found == "vault" and not self._unmount()):
            raise VaultError(OTHER_MOUNT)
        key = typed or self.keys.load()
        if key is None:
            raise VaultError(KEY_MISSING, "key_missing")
        self.progress("opening", 0, 0)
        self._open(key)
        if typed:
            try:        # only a key that just opened the vault is ever saved
                self.keys.save(typed)
                if self.last_problem() == UNSAVED:
                    self.note(None)
            except VaultError:
                self.note(UNSAVED)

    def close(self) -> bool:
        """Quit, once the service and the engine have stopped. Never forced. False when
        something still uses the vault: it then stays open, and settings says so."""
        if not self.applies() or self._state() not in ("active", "disabling"):
            return True
        with self._alone():
            closed = self._unmount()
        if not closed:
            self.note(STAYED_OPEN)
        elif self.last_problem() == STAYED_OPEN:
            self.note(None)
        return closed

    # -- steps -------------------------------------------------------------------------------------------

    def _record(self, record: dict, step: str) -> None:
        record["step"] = step
        self._write(record)

    def _is_plain_copy(self, path: Path, record: dict) -> bool:
        """Whether `path` is the very folder the record names, by the inode number a rename
        keeps. Linux gives a deleted folder's number to a new one, so a copy that held
        something must still hold something. Only for a path with nothing mounted on it."""
        made = record.get("plain_copy_inode")
        return (made is not None and folder_inode(path) == made
                and (not record.get("plain_copy_held") or holds_anything(path)))

    def _remove_tree(self, path: Path) -> None:
        """Deletes a real folder and all in it. Links go as links. Refuses, with nothing
        deleted, when another disk is mounted inside."""
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise OSError(errno.ENOTDIR, "Not a folder of Harbor's")
        for folder, _, _ in os.walk(path, followlinks=False):
            if os.lstat(folder).st_dev != info.st_dev:
                raise OSError(errno.EXDEV, "Another disk is mounted inside")
        self._empty(os.open(path, _FOLDER))
        self.files.rmdir(path)

    def _empty(self, fd: int) -> None:
        try:
            if os.fstat(fd).st_mode & 0o700 != 0o700:
                os.fchmod(fd, 0o700)
            for name in sorted(os.listdir(fd)):
                if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    self._empty(os.open(name, _FOLDER, dir_fd=fd))
                    self.files.rmdir(name, dir_fd=fd)
                else:
                    self.files.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)

    def _copy(self, source: Path, target: Path, skip: frozenset[str] | set[str]) -> None:
        """Into an existing folder: modes, times and links kept.
        A folder's details come last, since filling it changes its time and a read-only one
        couldn't be filled."""
        folders, tree = [], list_tree(source, skip)
        for number, (path, info) in enumerate(tree.items()):
            self.progress("copying", number, len(tree))
            here, there = source / path, target / path
            try:
                if stat.S_ISDIR(info.st_mode):
                    self.files.mkdir(there)
                    folders.append((there, info))
                elif stat.S_ISLNK(info.st_mode):
                    self.files.symlink(os.readlink(here), there)
                    self.files.set_details(there, info)
                else:
                    self.files.copy_file(here, there)
                    self.files.set_details(there, info)
            except PermissionError:
                raise VaultError(f"Harbor couldn't copy ~/.moe/{path}.") from None
        for there, info in reversed(folders):
            self.files.set_details(there, info)

    def _verify(self, original: Path, copy: Path, *, skip_original=frozenset(), skip_copy=frozenset()) -> None:
        """Every folder, link and file of the original is in the copy with the same kind, link
        target, permissions and content (SHA-256), and the copy has nothing else."""
        first, second = list_tree(original, skip_original), list_tree(copy, skip_copy)

        def need(same: bool, path: str) -> None:
            if not same:
                raise VaultError(f"The copy of ~/.moe/{path} didn't match the original, so nothing was deleted.",
                                 "verify")

        for path in sorted(first.keys() ^ second.keys()):
            need(False, path)
        for number, (path, info) in enumerate(first.items()):
            self.progress("checking", number, len(first))
            other, here, there = second[path], original / path, copy / path
            need(stat.S_IFMT(info.st_mode) == stat.S_IFMT(other.st_mode), path)
            if stat.S_ISLNK(info.st_mode):
                need(os.readlink(here) == os.readlink(there), path)
                continue
            need(stat.S_IMODE(info.st_mode) == stat.S_IMODE(other.st_mode), path)
            if stat.S_ISREG(info.st_mode):
                need(info.st_size == other.st_size and _digest(here) == _digest(there), path)

    def _sync_tree(self, root: Path) -> None:
        """On the disk, every file and folder, and an error if one didn't get there. The one
        sync first makes the rest quick."""
        self.progress("saving", 0, 0)
        self.files.sync()
        for path, info in list_tree(root).items():
            if not stat.S_ISLNK(info.st_mode):
                self.files.fsync(root / path)
        self.files.fsync(root)

    @staticmethod
    def _same_disk(first: Path, second: Path) -> bool:
        def device(path: Path) -> int:
            while not present(path):
                path = path.parent
            return os.lstat(path).st_dev
        return device(first) == device(second)

    # -- turning it on --------------------------------------------------------------------------------------

    def _turn_on_noting(self) -> None:
        """A turn-on that fails leaves Harbor as it was, with a note."""
        try:
            self._turn_on()
            self.note(None)
        except Exception as error:  # noqa: BLE001 - undone already, or tried once more here
            full = isinstance(error, OSError) and error.errno == errno.ENOSPC
            if self._state() == "migrating":
                try:
                    self._roll_back()
                except OSError as again:
                    if again.errno == errno.ENOSPC:
                        raise VaultError(self._full_disk()) from None
                    raise
            if self._state() is None:
                if full:
                    self.note(f"Harbor couldn't turn on its vault: the disk filled up while it copied your data "
                              f"into {self.layout.cipher}. That copy is deleted again and your data is where it "
                              "was. Free some space, and try again.")
                else:
                    self.note(f"Harbor couldn't turn on its vault: {plain_words(error)} Your data is where it was.")

    def _full_disk(self) -> str:
        """The disk is full and an undone turn-on can't finish: which folder holds the space."""
        holder = self.layout.cipher if present(self.layout.cipher) else self.layout.staging
        return (f"The disk is full. Harbor was turning on its vault and is putting your data back as it was; "
                f"{holder} takes up the space. Free some space elsewhere, and open Harbor again.")

    def _check_can_turn_on(self) -> None:
        layout, home = self.layout, self.layout.home
        check = self.available or (lambda: availability(runner=self.runner, user_home=home.parent,
                                                        mountinfo=self.mountinfo, ask_store=False))
        possible, why = check()
        if not possible:
            raise VaultError(why)
        if self.mounted() != "none":
            raise VaultError("Something is already mounted on ~/.moe.")
        if folder_inode(home) is None or os.lstat(home).st_uid != os.getuid():
            raise VaultError("~/.moe isn't a folder of yours (it may be a link), so it can't become the vault.")
        for copy in (layout.staging, layout.returning):
            if present(copy):
                raise VaultError(f"A plain copy from an earlier attempt is still at {copy}.")
        support, inside = os.path.realpath(layout.support), os.path.realpath(home)
        if support == inside or support.startswith(inside + "/"):
            raise VaultError("Harbor's vault can't be kept inside ~/.moe.")
        if re.search(r"[,\\\x00-\x1f]", f"{layout.cipher}{home}"):
            # The mount table and fusermount3 both write these in other ways.
            raise VaultError("The vault can't be used in a folder whose name has a comma or a backslash in it.")
        user = self.users(home)
        if user:
            raise VaultError(f"{user} is using ~/.moe. Quit it, and turn the vault on again.")
        for name in LINKS_REFUSED:
            if os.path.islink(home / name):
                raise VaultError(f"~/.moe/{name} is a link, so what Harbor keeps there can't move into the vault.")
        if present(layout.engine) and folder_inode(layout.engine) is None:
            raise VaultError(f"{layout.engine} isn't a real folder, so the models can't move there.")
        if holds_anything(layout.engine / "models"):
            raise VaultError(f"{layout.engine / 'models'} already holds models, and Harbor never merges two folders of "
                             "them.")
        if present(home / MODELS):
            if not self._same_disk(home, layout.engine):
                raise VaultError(f"Harbor's models can't move to {layout.engine}, which is on another disk.")
            if os.path.islink(home / MODELS) and not os.path.isabs(os.readlink(home / MODELS)):
                raise VaultError(f"~/.moe/{MODELS} is a link that would break when it moves.")
        taken = next((name for name in sorted(HOUSEKEEPING) if present(home / name)), None)
        if taken:
            raise VaultError(f"~/.moe/{taken} has a name Harbor keeps for the vault. Remove it, and turn the vault on "
                             "again.")
        self._remove_stale_sockets()
        if self.files.free(layout.support) < _room(list_tree(home, {MODELS})) + MARGIN:
            raise VaultError("There isn't enough free disk space to move Harbor's data into the vault.", "space")

    def _remove_stale_sockets(self) -> None:
        home = self.layout.home
        for name in STALE_SOCKETS:
            if os.path.islink(home / name.split("/")[0]) or folder_inode(home / name) is None:
                continue
            for parent, _, names in os.walk(home / name, followlinks=False):
                for entry in names:
                    path = os.path.join(parent, entry)
                    if stat.S_ISSOCK(os.lstat(path).st_mode):
                        self.files.unlink(path)

    def _create_cipher(self, key: str) -> None:
        """An empty encrypted folder whose master key is `key`."""
        program = self.runner.find("gocryptfs") or "gocryptfs"
        cipher = self.layout.cipher
        self.files.mkdir(cipher)
        # A password for the moment, so that if the next command did nothing, nothing would open.
        status, _ = self.runner.run([program, "-q", "-init", "--", str(cipher)], new_key().encode() + b"\n")
        if status == 0:
            line = key.encode() + b"\n"     # the master key, then the new password: the same digits
            status, _ = self.runner.run([program, "-q", "-passwd", "-masterkey=stdin", "--", str(cipher)], line + line)
        if status != 0:
            raise VaultError(f"The encrypted folder couldn't be made (gocryptfs ended with {status}).", "tool")
        old = cipher / f"{CONF}.bak"        # wraps the first master key, which never encrypted anything
        if present(old):
            self.files.unlink(old)
        try:
            with _open_file(cipher / CONF) as source:
                flags = set(json.load(source)["FeatureFlags"])
        except (OSError, ValueError, KeyError, TypeError):
            flags = set()
        if flags != FORMAT:
            raise VaultError("This gocryptfs makes encrypted folders in a form Harbor doesn't know, so Harbor won't use "
                             "it.")

    def _turn_on(self) -> None:
        """Moves ~/.moe into a new vault, then erases the plain copy. The service must not be
        running. Anything that fails before the vault is recorded on is undone."""
        layout, home, files = self.layout, self.layout.home, self.files
        if not present(home):
            files.mkdir(home)
        self._check_can_turn_on()
        # After a turn-off that couldn't remove the old key, never that key: the old recovery
        # key must not open the new vault.
        existing = None if present(layout.fresh_key) else self.keys.load()
        record = {"schema_version": shared.SCHEMA_VERSION, "state": "migrating", "mountpoint": str(home),
                  "cipher": str(layout.cipher), "engine": str(layout.engine),
                  "key_created": True if existing is None else None}
        try:
            self._record(record, "start")
            key = existing or new_key()
            if existing is None:
                self.keys.save(key)
                # Saved is not enough: a key that doesn't read back would leave no way in.
                if self.keys.load() != key:
                    raise VaultError("Harbor couldn't read back its new vault key.")
            self._record(record, "key")
            self._create_cipher(key)
            self._record(record, "cipher")
            record["plain_copy_inode"] = folder_inode(home)
            record["plain_copy_held"] = holds_anything(home) or None
            self._record(record, "moving")
            files.rename(home, layout.staging)
            files.mkdir(home)
            files.fsync(home.parent)
            self._record(record, "staged")
            self._mount_or_raise(key)
            self._record(record, "mounted")
            self.self_test()
            self._copy(layout.staging, home, {MODELS})
            # Closed and opened again before comparing, so what is compared is what was written
            # to the disk, and from the key alone, so the recovery key is known to work while the
            # plain copy still exists.
            self._unmount_or_raise()
            self._sync_tree(layout.cipher)
            self._mount_or_raise(key, by_key_alone=True, read_only=True)
            self._verify(layout.staging, home, skip_original={MODELS}, skip_copy=HOUSEKEEPING)
            self._unmount_or_raise()
            self._mount_or_raise(key)
            files.write_new(home / MARKER, str(uuid.uuid4()).encode())
            files.fsync(home)
            files.sync()
            self._record(record, "copied")
            # From here the vault is the copy that counts.
            record.update(state="active", step=None, erase_pending=True, key_created=None)
            self._write(record)
        except Exception:
            with contextlib.suppress(Exception):
                self._roll_back()
            raise
        # Only now: a turn-on that was undone must leave the mark for the next one.
        if present(layout.fresh_key):
            files.unlink(layout.fresh_key)
        self._erase_plain_copy()

    def _mount_or_raise(self, key: str, **how) -> None:
        status = self._mount(key, **how)
        if status != 0:
            raise VaultError(f"The new vault couldn't be opened (gocryptfs ended with {status}).", "tool")

    def _unmount_or_raise(self) -> None:
        if not self._unmount():
            raise VaultError(BUSY_HALF, "busy")

    def _erase_plain_copy(self) -> None:
        """The plain copy, once the vault is on: the one turning on moved aside, or the one a
        turn-off that was undone had made. Tried at every launch until it works. Only the
        folder the record names is erased, after the models are taken out of it: they stay
        outside the vault, gigabytes that aren't personal."""
        record, layout = self.read(), self.layout
        if not record or record["state"] != "active" or not record.get("erase_pending"):
            return
        for path in (layout.staging, layout.returning):
            try:
                if not present(path):
                    continue
                if self._is_plain_copy(path, record):
                    self._move_models(path / MODELS, layout.engine / "models")
                    self._remove_tree(path)
                else:
                    self.files.rmdir(path)      # only when nothing is in it
            except OSError:
                if self._is_plain_copy(path, record):
                    self.note(f"Harbor's vault is on, but Harbor couldn't delete the plain copy of your data at {path} yet. "
                              "It tries again each time it opens.")
                    return
                self.note(not_ours(path))
        record.update(erase_pending=None, plain_copy_inode=None, plain_copy_held=None)
        with contextlib.suppress(OSError):
            self._write(record)

    def _move_models(self, source: Path, target: Path) -> None:
        """In one rename. Raises rather than merge with models that are already there."""
        if not holds_anything(source):
            return
        self._make(target.parent)
        if folder_inode(target) is not None:
            self.files.rmdir(target)        # an empty one; a link can't be renamed over it
        self.files.rename(source, target)
        self.files.fsync(target.parent)
        self.files.fsync(source.parent)

    def _roll_back(self) -> None:
        """Undoes a turn-on, whatever step it reached. The encrypted copy and its key are
        deleted only once the plain copy is known to be at ~/.moe: it never left, or this puts
        it back, or a rollback cut short had."""
        layout, record = self.layout, self.read()
        if not record or record["state"] != "migrating":
            return
        self._unmount_or_raise()
        # A folder being deleted was renamed only once the plain copy was home: as good as "undoing".
        if record.get("step") != "undoing" and not present(layout.doomed):
            if record.get("plain_copy_inode") is not None and not self._bring_back(record):
                return
            # The plain copy is home, so the encrypted copy is never needed again. It goes before
            # "undoing" is saved: on a disk it filled, saving anything first would fail, and every
            # launch after would stop at the same place. First a rename, which takes no space, so
            # that a deletion cut short is never taken for a whole vault (_bring_back).
            if folder_inode(layout.cipher) is not None:
                self.files.rename(layout.cipher, layout.doomed)
                self.files.fsync(layout.support)
            if folder_inode(layout.doomed) is not None:
                self._remove_tree(layout.doomed)
            self._record(record, "undoing")
        for folder in (layout.cipher, layout.doomed):
            if folder_inode(folder) is not None:
                self._remove_tree(folder)
        if record.get("key_created"):
            with contextlib.suppress(VaultError):
                self.keys.remove()
        self._forget_record()

    def _bring_back(self, record: dict) -> bool:
        """The plain copy to ~/.moe, unless it is there. False when it is gone but the one in
        the vault had been checked whole, so the vault is simply on."""
        layout = self.layout
        if self._is_plain_copy(layout.staging, record):
            if present(layout.home) and holds_anything(layout.home):
                raise VaultError(STRAY, "stray")
            self.files.rename(layout.staging, layout.home)      # over the bare mount point, in one step
            self.files.fsync(layout.home.parent)
            return True
        if self._is_plain_copy(layout.home, record):
            return True
        if record.get("step") != "copied" or present(layout.doomed) or not present(layout.cipher):
            raise VaultError("Harbor was turning on its vault, and the plain copy of your data is missing. The encrypted "
                             f"copy at {layout.cipher} and its key are kept untouched. If you moved {layout.staging}, "
                             "put it back, and open Harbor again.")
        record.update(state="active", step=None, key_created=None, plain_copy_inode=None, plain_copy_held=None)
        self._write(record)
        self.note(TURNED_ON_ANYWAY)
        return False

    # -- turning it off ---------------------------------------------------------------------------------------

    def _turn_off_noting(self, typed: str | None) -> None:
        before = self.last_problem()
        try:
            self._turn_off()
        except Exception as error:  # noqa: BLE001 - undone already, or tried once more here
            if self._state() == "disabling":
                self._resume_turn_off()
            if self._state() == "active":
                after = self.last_problem()
                self.note(f"Harbor couldn't turn off its vault: {plain_words(error)} Your data is still in the vault."
                          + (f" {after}" if after and after != before else ""))
        self._unlock(typed)     # an undo may have closed it

    def _check_can_turn_off(self) -> None:
        layout, home = self.layout, self.layout.home
        for copy in (layout.staging, layout.returning):
            if present(copy):
                raise VaultError(f"A plain copy of your data is still at {copy}. Delete it, and turn the vault off "
                                 "again.")
        user = self.users(home)
        if user:
            raise VaultError(f"{user} is using ~/.moe. Quit it, and turn the vault off again.")
        if holds_anything(layout.engine / "models"):
            if holds_anything(home / MODELS):
                raise VaultError(f"Harbor's models are in two places, ~/.moe/{MODELS} and {layout.engine / 'models'}. "
                                 "Keep one, and turn the vault off again.")
            # Gigabytes, moved by a rename: a copy cut short could lose them.
            if not self._same_disk(layout.engine, home.parent):
                raise VaultError("Harbor's models are on a different disk from ~/.moe, so they can't be moved back "
                                 "safely. Move them to the same disk, and turn the vault off again.")
        self._remove_stale_sockets()
        if self.files.free(home.parent) < _room(list_tree(home, HOUSEKEEPING)) + MARGIN:
            raise VaultError("There isn't enough free disk space to move Harbor's data out of the vault.", "space")

    def _turn_off(self) -> None:
        """Moves the data out into a plain ~/.moe, then deletes the encrypted copy and the key.
        Until the vault is closed, the vault is the copy that counts; after that, the plain
        copy, which was compared with it right before."""
        layout, home, files = self.layout, self.layout.home, self.files
        record = self.read()
        identity = self._marker() if self.mounted() == "vault" else None
        if not record or record["state"] != "active" or identity is None:
            raise VaultError("Harbor's vault is locked, so it can't be turned off. Open Harbor with the vault's key, or its "
                             "recovery key, first.")
        if record.get("erase_pending"):
            raise VaultError("A plain copy of your data is still waiting to be deleted. Open Harbor once more, then turn "
                             "the vault off.")
        self._check_can_turn_off()
        record.update(state="disabling", plain_copy_inode=None, plain_copy_held=None)
        try:
            self._record(record, "copying-out")
            files.mkdir(layout.returning)
            # Recorded before anything is in it: an undo erases this folder and no other.
            record["plain_copy_inode"] = folder_inode(layout.returning)
            self._write(record)
            self._copy(home, layout.returning, HOUSEKEEPING)
            self._sync_tree(layout.returning)
            # As late as can be: what was written into the vault meanwhile would be lost with it.
            self._verify(home, layout.returning, skip_original=HOUSEKEEPING)
            # A vault that closed leaves its bare mount point, whose copy would be empty and match.
            if self.mounted() != "vault" or self._marker() != identity:
                raise VaultError("Harbor's vault closed while its data was being copied out, so nothing was deleted.")
            if not self._unmount():
                raise VaultError(BUSY_OFF, "busy")
            record["plain_copy_held"] = holds_anything(layout.returning) or None
            self._record(record, "detached")
            self._finish_turn_off(record)
        except Exception:
            with contextlib.suppress(Exception):
                self._resume_turn_off()
            raise

    def _finish_turn_off(self, record: dict) -> None:
        """From "detached": the checked plain copy becomes ~/.moe, in one rename over the bare
        mount point, the models go back into it, and only then is the vault recorded off and
        deleted. A disk too full for that record finishes at a later launch; the encrypted copy
        is not deleted first to make room."""
        layout = self.layout
        if not self._is_plain_copy(layout.home, record):
            if present(layout.home) and holds_anything(layout.home):
                raise VaultError("Files appeared in ~/.moe while Harbor was turning off its vault. Harbor left them "
                                 "untouched. Move them somewhere else, and open Harbor again.", "stray")
            if not self._is_plain_copy(layout.returning, record):
                raise VaultError(SWAPPED_COPY)
            self.files.rename(layout.returning, layout.home)
            self.files.fsync(layout.home.parent)
        try:
            self._move_models(layout.engine / "models", layout.home / MODELS)
        except OSError:     # models are in both places: they stay so, and Harbor starts
            self.note(f"Harbor's vault is off, but its models couldn't be moved back. They are in {layout.engine / 'models'}. "
                      f"Move them to ~/.moe/{MODELS}.")
        try:
            self._write({"schema_version": shared.SCHEMA_VERSION, "state": "off", "mountpoint": record["mountpoint"],
                         "cipher": record.get("cipher"), "engine": record.get("engine")})
        except OSError:
            self.note(UNRECORDED)
            raise VaultError(UNRECORDED, "space") from None
        self._clean_up_after_turn_off()

    def _clean_up_after_turn_off(self) -> None:
        """At once, and at every launch until it is done. Never a reason not to start."""
        layout, files = self.layout, self.files
        waiting = ("Harbor's vault is off and your data is back in ~/.moe, but Harbor couldn't delete the encrypted copy "
                   f"at {layout.cipher} yet. It tries again each time it opens.")
        with contextlib.suppress(OSError):
            if present(layout.cipher):
                self._remove_tree(layout.cipher)
        try:
            self.keys.remove()
        except VaultError:
            with contextlib.suppress(OSError):
                if not present(layout.fresh_key):
                    files.write_new(layout.fresh_key, b"")
        for folder in (layout.engine / "models", layout.engine):
            with contextlib.suppress(OSError):
                files.rmdir(folder)         # only when nothing is in it
        with contextlib.suppress(OSError):
            if present(layout.turn_off):
                files.unlink(layout.turn_off)
        if present(layout.cipher):
            self.note(waiting)
            return
        with contextlib.suppress(OSError):
            self._forget_record()
        if self.last_problem() in (waiting, UNRECORDED):
            self.note(None)

    def _resume_turn_off(self) -> None:
        """A turn-off that failed or was cut short. Before the vault was closed, the copy goes
        and the vault is on again. After, the checked plain copy becomes ~/.moe."""
        layout, record = self.layout, self.read()
        if not record or record["state"] != "disabling":
            return
        ours = self._is_plain_copy(layout.returning, record)
        if record.get("step") == "detached":
            if not self._unmount():
                raise VaultError(BUSY_OFF, "busy")
            if ours or self._is_plain_copy(layout.home, record):
                self._finish_turn_off(record)
                return
            if folder_inode(layout.cipher) is None:
                raise VaultError("Harbor was turning off its vault, and both copies of your data have been moved or "
                                 f"replaced from outside Harbor. Harbor changed nothing. {layout.state} records how far "
                                 "it got.")
            self.note(SWAPPED_COPY)         # the vault is as it was when it was copied
        elif present(layout.returning):
            with contextlib.suppress(OSError):
                if ours:
                    self._remove_tree(layout.returning)
                else:
                    self.files.rmdir(layout.returning)      # only when nothing is in it
            if present(layout.returning) and not ours:
                self.note(not_ours(layout.returning))
        erase = ours and present(layout.returning)          # later, if it couldn't be now
        record.update(state="active", step=None, erase_pending=erase or None, plain_copy_held=None,
                      plain_copy_inode=record["plain_copy_inode"] if erase else None)
        self._write(record)

    # -- does it behave like a disk -----------------------------------------------------------------------------

    def self_test(self) -> None:
        """What Harbor's stores rely on, tried for real in the open vault: at every launch, and
        before any data goes in."""
        home, folder = self.layout.home, self.layout.home / SELF_TEST
        doing = "opening its folder"
        try:
            info = os.lstat(home)
            _need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)
            if present(folder):
                self._remove_tree(folder)
            self.files.mkdir(folder)
            for doing, check in _CHECKS:
                check(folder)
            doing = "deleting files"
            self._remove_tree(folder)
        except Exception as error:  # noqa: BLE001 - whatever it was, this vault can't be trusted with data
            with contextlib.suppress(OSError):
                self._remove_tree(folder)
            raise VaultError(f"Harbor won't use its encrypted vault, because it failed a check: {doing}. Your data is "
                             "still there. Updating gocryptfs may help.", "self_test") from error


_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _need(condition: bool) -> None:
    if not condition:
        raise OSError("Not as expected")


def _check_replace(folder: Path) -> None:
    (folder / "a").write_bytes(b"old")
    with open(folder / "b", "wb") as out:
        out.write(b"new" * 5000)
        out.flush()
        os.fsync(out.fileno())
    os.replace(folder / "b", folder / "a")
    fd = os.open(folder, _FOLDER)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _need((folder / "a").read_bytes() == b"new" * 5000 and not (folder / "b").exists())


def _check_modes(folder: Path) -> None:
    path = folder / "mode"
    path.touch()
    for mode in (0o600, 0o400, 0o640):
        os.chmod(path, mode)
        _need(stat.S_IMODE(os.lstat(path).st_mode) == mode)


def _check_links(folder: Path) -> None:
    os.symlink("a", folder / "link")
    _need(os.readlink(folder / "link") == "a")
    try:
        fd = os.open(folder / "link", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as error:
        _need(error.errno == errno.ELOOP)
    else:
        os.close(fd)
        _need(False)


def _check_cut(folder: Path) -> None:
    """Shortened by name while another handle has it open."""
    path = folder / "cut"
    path.write_bytes(b"x" * 10000)
    with open(path, "r+b", buffering=0) as held:
        os.truncate(path, 5000)
        held.seek(5000)
        held.write(b"y" * 5000)
    _need(path.read_bytes() == b"x" * 5000 + b"y" * 5000)


def _check_locks(folder: Path) -> None:
    with open(folder / "lock", "wb") as one, open(folder / "lock", "wb") as two:
        fcntl.flock(one, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(two, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
    _need(False)


def _check_database(folder: Path) -> None:
    import sqlite3
    path = folder / "check.db"
    one, two = sqlite3.connect(path), sqlite3.connect(path)
    try:
        _need(one.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal")
        one.execute("CREATE TABLE t (n INTEGER, body TEXT)")
        one.executemany("INSERT INTO t VALUES (?, ?)", ((n, "x" * 500) for n in range(200)))
        one.commit()
        _need(two.execute("SELECT count(*) FROM t").fetchone()[0] == 200)
        two.execute("DELETE FROM t WHERE n < 100")
        two.commit()
        _need(one.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0)
        _need(one.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    finally:
        one.close()
        two.close()
    again = sqlite3.connect(path)
    try:
        _need(again.execute("SELECT count(*), min(n) FROM t").fetchone() == (100, 100))
    finally:
        again.close()


_CHECKS = (("replacing a file", _check_replace), ("file permissions", _check_modes), ("links", _check_links),
           ("shortening an open file", _check_cut), ("file locks", _check_locks), ("its databases", _check_database))


# --- the command ------------------------------------------------------------------------------------------------

PROGRESS_S = 0.5
USAGE = ("usage: python -m service.linux.vault status | mount [--prompt] [--passphrase] [--progress] "
         "[--agreed-on | --agreed-off] | recover [--prompt] [--passphrase] [--progress] | unmount | decline")
_AGREED = {"--agreed-on": "on", "--agreed-off": "off"}
_OPTIONS = {"mount": {"--prompt", "--passphrase", "--progress", *_AGREED},
            "recover": {"--prompt", "--passphrase", "--progress"}, "unmount": set(), "status": set(), "decline": set()}


PR_SET_DUMPABLE = 4


def keep_out_of_dumps() -> list[str]:
    """For a process that will hold the key: no core file, and nothing but root may read its
    memory or attach to it (PR_SET_DUMPABLE 0). Swap is not covered: see docs/linux/vault.md.
    Returns what couldn't be set, for the log; neither stops the work."""
    import ctypes
    import resource
    missed = []
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (OSError, ValueError):
        missed.append("core files")
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
            missed.append("dumpable")
    except (OSError, AttributeError):
        missed.append("dumpable")
    return missed


def main(arguments: list[str]) -> int:
    """For the launcher. The last line on standard output is JSON, never with a secret in it:
    {"ok": true} and what settings shows, or {"ok": false, "code", "message", "recovery"}.
    Exit status 0, or 76 (shared.LOCKED_EXIT) when the service must not start; 64 for a
    wrong command.

    Either can carry "needs": "passphrase" (ask for it and run the command again with
    --passphrase) or "keyring" (--prompt lets the desktop ask). Beside {"ok": true} it means
    a requested turn-on is waiting for it, and Harbor may start without.

    With --progress, lines like {"step": "copying", "done": 12, "total": 90} come first:
    "opening", "copying", "checking" or "saving", with 0 of 0 where nothing is counted. Nobody
    has to read them: a launcher that is gone never stops the work.

    `recover` reads the recovery key from standard input, one line. With --passphrase the next
    line (for `mount`, the only one) unlocks Harbor's own password file: this is another
    process than the one the person typed it in."""
    command, options = (arguments[0] if arguments else ""), arguments[1:]
    agreed = [_AGREED[option] for option in options if option in _AGREED]
    if (not hostplatform.IS_LINUX or command not in _OPTIONS or not set(options) <= _OPTIONS[command]
            or len(agreed) > 1):
        print(USAGE, file=sys.stderr)
        return 64

    def say(**fields) -> None:
        with contextlib.suppress(OSError, ValueError):
            print(json.dumps(fields), flush=True)

    last = [None, 0.0]

    def progress(step: str, done: int, total: int) -> None:
        now = time.monotonic()
        if step != last[0] or now - last[1] >= PROGRESS_S:
            last[:] = step, now
            say(step=step, done=done, total=total)

    if (missed := keep_out_of_dumps()):
        print("couldn't keep the vault key out of: " + ", ".join(missed), file=sys.stderr)
    vault = None
    try:
        vault = Vault.standard(prompt="--prompt" in options)
        if "--progress" in options:
            vault.progress = progress
        typed = sys.stdin.readline() if command == "recover" else None
        if "--passphrase" in options:
            store = vault.keys.store
            try:
                store.unlock(sys.stdin.readline().rstrip("\n"))
            except store.SecretsError as error:
                raise VaultError(str(error), "key_unreadable") from None
        if command in ("mount", "recover"):
            vault.prepare(typed, agreed=agreed[0] if agreed else None)
        elif command == "unmount":
            if not vault.close():
                raise VaultError(STAYED_OPEN, "busy")
        elif command == "decline":
            vault.decline()
        waits = vault.applies() and present(vault.layout.turn_on) and vault.keys.needs() == "passphrase"
        say(ok=True, **vault.status(), **({"needs": "passphrase"} if waits else {}))
        return 0
    except VaultError as error:
        needs = vault.keys.needs() if vault is not None and error.code == "key_unreadable" else None
        say(ok=False, code=error.code, message=plain_words(error), recovery=error.recovery_helps,
            **({"needs": needs} if needs else {}))
    except Exception as error:  # noqa: BLE001 - a traceback could quote what was typed
        say(ok=False, code="unavailable", message=plain_words(error), recovery=False)
    return shared.LOCKED_EXIT


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

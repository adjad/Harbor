"""Where Harbor keeps passwords, keys and tokens on Linux.

Two places, never both at once, and never a plain file:

- the desktop's keyring, through the Secret Service on the session bus (GNOME Keyring,
  KWallet, KeePassXC, oo7);
- an encrypted file, `$XDG_DATA_HOME/harbor/secrets.v1`, opened with a passphrase the
  person types. It exists only after the person asked for it (create_file), and while it
  exists it is the store: Harbor never looks in one place and then quietly in the other,
  so a secret is never in two places or lost between them. It is offered only on proof that
  there is no keyring; a keyring that fails for now is "unavailable", and one Harbor has
  used before (the empty file `keyring-used`) is named before a file may hide it.

With neither usable, saving fails with a sentence that can be shown as it is. A caller
must pass that on, not write the secret somewhere else.

What this does not protect against: any program running as the person can ask the Linux
keyring for any item, as any program of the same Mac user can run `security`. Harbor's own
sandboxed commands are the exception: they cannot reach the session bus (linux/jail).
Where no keyring runs, such a program can also pose as one and be handed what is saved.

Every call here can block (the bus, a passphrase's key derivation, an unlock dialog).
From the event loop use the a* versions. A plain call made there anyway gets a short
limit and never a dialog, so it cannot stall the service for long.

No value, passphrase or account name is ever logged or put in an error.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import logging
import os
import pwd
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

APP = "harbor"
SCHEMA = "com.harbor.assistant.Credential"
MAX_VALUE_BYTES = 4096
# A dialog needs a person to notice it and type; everything else answers at once.
PROMPT_S = 60.0
CALL_S = 10.0
LOOP_S = 3.0
STATUS_CACHE_S = 5.0


class SecretsError(Exception):
    """The store could not do it. str() is a whole sentence to show; it names no secret."""


class SecretsLocked(SecretsError):
    """The store is there and needs unlocking first."""


class SecretsUnavailable(SecretsError):
    """There is no usable store on this computer right now."""


class NoKeyring(SecretsUnavailable):
    """Proven: no session bus, or a bus that says nobody provides a keyring or can be
    started to. The only answer on which the encrypted file is offered."""

    def __init__(self):
        super().__init__(NO_STORE)


NO_STORE = ("Harbor found no keyring to keep your passwords in. Set a passphrase in Settings "
            "to keep them in an encrypted file instead.")
KEYRING_LOCKED = "Your keyring is locked. Unlock it in Settings, then try again."
FILE_LOCKED = "Harbor's saved passwords are locked. Enter your passphrase in Settings to unlock them."
KEYRING_SILENT = "Your keyring didn't answer. Check that it is running, then try again."
KEYRING_GONE = ("Harbor kept passwords in a keyring on this computer, and that keyring isn't "
                "there now. Start it, then try again.")
LEAVES_KEYRING = ("Harbor kept passwords in a keyring on this computer, and that keyring isn't there "
                  "now. If you set a passphrase instead, Harbor no longer sees those passwords, and "
                  "you will have to sign in and enter your keys again. The old ones stay in that keyring, "
                  "and Harbor would use them again if its password file were ever deleted. When the "
                  "keyring is back, you can remove them in Settings.")
OLD_IN_KEYRING = ("Passwords are kept in an encrypted file. Older ones that Harbor saved are still in your "
                  "keyring, and Harbor would use them again if the file were deleted.")
EMPTIED = ("Your keyring works, but the passwords Harbor saved in it are gone, perhaps because the keyring "
           "was made anew. Sign in and enter your keys again.")
NOT_ALL_REMOVED = ("Harbor couldn't remove all of the older passwords from your keyring this time. Nothing "
                   "you need is gone: your passwords are in Harbor's encrypted file. Try again in a moment.")
KEPT_OLD = ("Some older passwords stay in your keyring, because Harbor's password file has none to take their "
            "place. If you don't need them, delete the entries that start with Harbor in your keyring app.")
BUSY = "Harbor's saved passwords are in use by another program. Try again in a moment."
FULL = "There is no room left for more passwords, so this one wasn't saved."
WEAK = "Choose a passphrase of at least 10 characters, and not the same few repeated."
DISMISSED = "The keyring stayed locked, so nothing was saved or read."
WRONG_PASSPHRASE = "That passphrase didn't open Harbor's saved passwords."
DAMAGED = ("The file that holds Harbor's saved passwords can't be read. It may be damaged, "
           "or other people may have access to it.")
NOT_SAVED = "The password could not be saved."
LEFT_IN_KEYRING = ("Passwords Harbor saved are still in your keyring, because it is locked or isn't "
                   "answering. Open your keyring app and delete the entries that start with Harbor.")
LEFT_IN_FILE = "The encrypted file with Harbor's saved passwords could not be removed."
LEFT_FOR_VAULT = ("Harbor's saved passwords are locked, and the key to its encrypted folder may be among "
                  "them, so they were kept. Enter your passphrase in Settings, then reset Harbor again.")
BAD_VALUE = "That password is empty or too long to save."
SAME_PASSPHRASE = "That is the passphrase Harbor's saved passwords already use. Choose a new one."
NO_PASSPHRASE = "Your passwords are in your keyring, which has no passphrase of Harbor's to change."
CHANGE_UNCHECKED = ("Harbor changed the passphrase but couldn't check the file afterwards. Unlock it with the "
                    "new passphrase; if that fails, try the old one.")


# --- names ----------------------------------------------------------------------------

def account_for(kind: str, identity: str) -> str:
    """An account name that says what an item is for without showing whose it is: the
    address is hashed, because any program can list the keyring's item names."""
    digest = hashlib.sha256(identity.strip().lower().encode("utf-8")).hexdigest()
    return f"{kind}:{digest}"


def data_dir() -> Path:
    """$XDG_DATA_HOME/harbor. A relative value is ignored, as the specification says."""
    raw = os.environ.get("XDG_DATA_HOME", "")
    base = Path(raw) if os.path.isabs(raw) else Path.home() / ".local" / "share"
    return base / "harbor"


def file_path() -> Path:
    return data_dir() / "secrets.v1"


def _used_mark() -> Path:
    return data_dir() / "keyring-used"


def _keyring_used() -> bool:
    """Whether Harbor has saved something in a keyring here. Yes when that can't be told."""
    try:
        os.lstat(_used_mark())
        return True
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _mark_used() -> None:
    if not _keyring_used():
        from service.paths import private_write_bytes
        try:
            private_write_bytes(_used_mark(), b"")
        except OSError:
            raise SecretsUnavailable(NOT_SAVED) from None


def _check_name(service: str, account: str) -> None:
    for part in (service, account):
        if not isinstance(part, str) or not part or len(part) > 512 or not part.isprintable():
            raise ValueError("a secret needs a service and an account name")


def _encode(value: str) -> bytes:
    if not isinstance(value, str):
        raise SecretsError(BAD_VALUE)
    try:
        raw = value.encode("utf-8")
    except UnicodeEncodeError:
        raise SecretsError(BAD_VALUE) from None
    if not raw or len(raw) > MAX_VALUE_BYTES or b"\0" in raw:
        raise SecretsError(BAD_VALUE)
    return raw


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


# --- the keyring ----------------------------------------------------------------------

class RealKeyringRefused(PermissionError):
    """The person's real keyring or password file was refused, because a test is running."""


def _under_test() -> bool:
    return bool(os.environ.get("PYTEST_CURRENT_TEST")) or os.environ.get("HARBOR_KEYCHAIN_LEGACY") == "off"


def _bus_address() -> str:
    """The session bus. Empty when there is none: not named, and no socket in its usual place."""
    if address := os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return address
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if not os.path.isabs(runtime):
        return ""
    usual = os.path.join(runtime, "bus")
    try:
        os.stat(usual)
    except FileNotFoundError:
        return ""
    except OSError:
        pass                            # can't tell: connecting will say so
    return f"unix:path={usual}"


def _real_connect(watch: Callable):
    """A connection to the session bus. `watch` gets its socket before anything waits on it:
    the library's own dbus_init waits for two replies with no limit."""
    # A test must never reach the keyring of the person running it. Tests put their own
    # stand-in in CONNECT.
    if _under_test():
        raise RealKeyringRefused("secrets: a real session bus is refused here")
    return _connect(watch)


def _connect(watch: Callable):
    from jeepney.bus import get_bus
    from jeepney.io.blocking import DBusConnection, prep_socket
    from secretstorage import add_match_rules
    if not (address := _bus_address()):
        raise NoKeyring
    try:
        sock = prep_socket(get_bus(address), timeout=2.0)
    except FileNotFoundError:
        raise NoKeyring from None           # an address, and no socket there
    watch(sock)
    try:
        connection = DBusConnection(sock)
        add_match_rules(connection)
    except BaseException:
        sock.close()
        raise
    return connection


CONNECT: Callable = _real_connect


def _close(connection) -> None:
    with contextlib.suppress(Exception):
        connection.close()


class _Keyring:
    name = "keyring"

    def __init__(self):
        self._lock = threading.Lock()

    @contextlib.contextmanager
    def _bus(self, limit: float):
        """One connection for one operation, cut off after `limit` seconds, waiting for
        another operation included. SecretStorage waits for a reply for ever, and a provider
        that stops answering must not hold a thread: shutting the socket ends the wait."""
        import secretstorage
        deadline = time.monotonic() + limit
        if not self._lock.acquire(timeout=limit):
            raise SecretsUnavailable(KEYRING_SILENT)
        connection, timer = None, None

        def watch(sock):
            nonlocal timer

            def stop():
                with contextlib.suppress(OSError):
                    sock.shutdown(2)
            timer = threading.Timer(max(0.01, deadline - time.monotonic()), stop)
            timer.daemon = True
            timer.start()
        try:
            try:
                connection = CONNECT(watch)
                if not secretstorage.check_service_availability(connection):
                    raise NoKeyring
                yield connection
            except (SecretsError, RealKeyringRefused):
                raise
            except secretstorage.LockedException:
                raise SecretsLocked(KEYRING_LOCKED) from None
            except secretstorage.PromptDismissedException:
                raise SecretsLocked(DISMISSED) from None
            except Exception as exc:  # noqa: BLE001 - another program's answer can break anywhere
                # Also the library's "not available": it says that of a provider that died
                # while answering or failed to start, so it is no proof there is none.
                # `from None`, and the type only: a bus error can quote what was sent.
                log.warning("the keyring did not complete a request (%s)", type(exc).__name__)
                raise SecretsUnavailable(KEYRING_SILENT) from None
        finally:
            if timer is not None:
                timer.cancel()
            if connection is not None:
                _close(connection)
            self._lock.release()

    @staticmethod
    def _collection(connection, *, prompt: bool, anew: bool = False):
        """The default collection, unlocked. Never the "session" one, which forgets
        everything at logout. None when the keyring has no default collection yet, no dialog
        may be shown and Harbor never saved anything in it. If it did, what it saved is
        somewhere this can't see (KeePassXC shows no collection while its database is
        closed), so nothing is known about it, and only `anew`, the person's own Unlock,
        may start an empty one."""
        import secretstorage
        try:
            collection = secretstorage.Collection(connection)
        except secretstorage.ItemNotFoundException:
            if _keyring_used() and not anew:
                raise SecretsUnavailable(KEYRING_GONE) from None
            if not prompt:
                return None
            collection = secretstorage.get_default_collection(connection)
        if collection.is_locked():
            if not prompt:
                raise SecretsLocked(KEYRING_LOCKED)
            if collection.unlock(timeout=PROMPT_S) or collection.is_locked():
                raise SecretsLocked(DISMISSED)
        return collection

    @staticmethod
    def _attributes(service: str, account: str) -> dict[str, str]:
        return {"xdg:schema": SCHEMA, "application": APP, "service": service, "account": account}

    def get(self, service, account, *, limit, prompt):
        with self._bus(limit) as bus:
            collection = self._collection(bus, prompt=prompt)
            if collection is None:
                return None
            items = list(collection.search_items(self._attributes(service, account)))
            if not items:
                return None
            # One item normally. Should another program have added a twin, the newest wins.
            item = items[0] if len(items) == 1 else max(items, key=lambda each: each.get_modified())
            with contextlib.suppress(SecretsError):
                _mark_used()
            return bytes(item.get_secret())

    def set(self, service, account, value, label, *, limit, prompt):
        with self._bus(limit) as bus:
            collection = self._collection(bus, prompt=prompt)
            if collection is None:
                raise SecretsLocked(KEYRING_LOCKED)
            _mark_used()          # first: what is saved must never be without its mark
            item = collection.create_item(label, self._attributes(service, account), value, replace=True)
            if not hmac.compare_digest(bytes(item.get_secret()), value):
                raise SecretsUnavailable(NOT_SAVED)

    def delete(self, service, account, *, limit, prompt):
        with self._bus(limit) as bus:
            collection = self._collection(bus, prompt=prompt)
            if collection is not None:
                for item in list(collection.search_items(self._attributes(service, account))):
                    item.delete()
                if _keyring_used() and not self._any(collection):
                    with contextlib.suppress(OSError):      # the last one, so nothing can go missing
                        _used_mark().unlink(missing_ok=True)

    @staticmethod
    def _any(collection) -> bool:
        return any(True for _ in collection.search_items({"xdg:schema": SCHEMA, "application": APP}))

    def open(self, *, limit: float, prompt: bool) -> None:
        with self._bus(limit) as bus:
            self._collection(bus, prompt=prompt)

    def erase(self, goes, *, limit: float) -> bool:
        """Delete the items Harbor saved for which `goes(service, account)`, and look again.
        True when nothing at all is left. Never shows a dialog."""
        with self._bus(limit) as bus:
            collection = self._collection(bus, prompt=False)
            if collection is None:
                return True
            ours = {"xdg:schema": SCHEMA, "application": APP}

            def found() -> tuple[list, list]:
                go, kept = [], []
                for item in collection.search_items(ours):
                    names = item.get_attributes()
                    (go if goes(names.get("service"), names.get("account")) else kept).append(item)
                return go, kept
            for item in found()[0]:
                item.delete()
            left, kept = found()
            if left:
                raise SecretsUnavailable(LEFT_IN_KEYRING)
            return not kept

    def exists(self, service, account, *, limit):
        import secretstorage
        with self._bus(limit) as bus:
            try:
                collection = secretstorage.Collection(bus)
            except secretstorage.ItemNotFoundException:
                if _keyring_used():
                    raise SecretsUnavailable(KEYRING_GONE) from None
                return False
            # A locked collection can be searched by attribute, but some answer "nothing"
            # for all they hold, so only a find counts then.
            if any(True for _ in collection.search_items(self._attributes(service, account))):
                return True
            if collection.is_locked():
                raise SecretsLocked(KEYRING_LOCKED)
            return False

    def unlock(self, passphrase=None):
        with self._bus(PROMPT_S + CALL_S) as bus:
            self._collection(bus, prompt=True, anew=True)

    def state(self, *, limit) -> tuple[str, str]:
        import secretstorage
        with self._bus(limit) as bus:
            try:
                collection = secretstorage.Collection(bus)
                if collection.is_locked():
                    return "locked", KEYRING_LOCKED
                if _keyring_used() and not self._any(collection):
                    return "ready", EMPTIED
            except secretstorage.ItemNotFoundException:
                if _keyring_used():
                    return "locked", "Harbor can't see the keyring it saved your passwords in. Open it, or choose Unlock."
                return "locked", "Your keyring has not been set up yet. Choose Unlock to set it up."
        return "ready", "Passwords are kept in your desktop's keyring."


# --- the encrypted file ---------------------------------------------------------------

# scrypt at 128 MiB, about a third of a second on a laptop. These are the only settings
# read back: a file that names weaker or enormous ones is refused, not obeyed.
_SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}
_FILE_LIMIT = 4 * 1024 * 1024
MIN_PASSPHRASE = 10
MIN_DISTINCT = 5
MAX_PASSPHRASE_BYTES = 1024


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text, size: int | None = None) -> bytes:
    raw = base64.b64decode(text, validate=True)
    if size is not None and len(raw) != size:
        raise ValueError
    return raw


def _passphrase(value) -> bytes:
    try:
        raw = value.encode("utf-8") if isinstance(value, str) else b""
    except UnicodeEncodeError:
        raw = b""
    if not raw or len(raw) > MAX_PASSPHRASE_BYTES:
        raise SecretsError(WRONG_PASSPHRASE)
    return raw


# After a wrong passphrase, this process waits before it answers: 0.5 s, then twice as long
# each time, up to 4 s, until a right one. It slows guessing through the routes; the file
# itself is guarded by scrypt.
WRONG_WAIT_S = 0.5
WRONG_WAIT_MAX_S = 4.0
_wrong_lock = threading.Lock()
_wrong_count = 0
_pause = time.sleep


# Changes of the passphrase derive their two keys one change at a time, before the file's
# lock: two at once would each hold scrypt's 128 MiB and guess the old passphrase in parallel.
_DERIVING = threading.BoundedSemaphore(1)


@contextlib.contextmanager
def _deriving():
    if not _DERIVING.acquire(timeout=CALL_S):
        raise SecretsUnavailable(BUSY)
    try:
        yield
    finally:
        _DERIVING.release()


def _after_wrong() -> None:
    global _wrong_count
    with _wrong_lock:
        _wrong_count += 1
        wait = min(WRONG_WAIT_S * 2 ** (_wrong_count - 1), WRONG_WAIT_MAX_S)
    _pause(wait)


def _after_right() -> None:
    global _wrong_count
    with _wrong_lock:
        _wrong_count = 0


def _new_passphrase(value) -> bytes:
    """A passphrase the person is choosing: long enough and not the same few characters."""
    raw = _passphrase(value)
    if len(value.strip()) < MIN_PASSPHRASE or len(frozenset(value)) < MIN_DISTINCT:
        raise SecretsError(WEAK)
    return raw


def _passphrase_key(passphrase: bytes, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase, salt=salt, n=_SCRYPT["n"], r=_SCRYPT["r"], p=_SCRYPT["p"],
                          maxmem=192 * 1024 * 1024, dklen=32)


class _File:
    """One AES-256-GCM box holding every item, so the file shows neither names nor how
    many there are. Its key is random and is itself wrapped by the passphrase's key, and
    each box is bound to its header, so neither part can be swapped for an older one's."""
    name = "file"

    def __init__(self):
        self._lock = threading.RLock()
        self._key: bytes | None = None      # held for this run only
        self._salt: bytes | None = None     # which file the key belongs to

    @staticmethod
    def present() -> bool:
        """Raises when it can't be told: taking that for "no" would save in the keyring, and
        the file's old value would come back later."""
        if _under_test() and data_dir() in _REAL_DATA_DIRS:
            raise RealKeyringRefused("secrets: the real password file is refused here")
        try:
            os.lstat(file_path())
            return True
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            raise SecretsUnavailable(DAMAGED) from None

    @contextlib.contextmanager
    def _held(self, limit: float):
        if not self._lock.acquire(timeout=limit):
            raise SecretsUnavailable(BUSY)
        try:
            yield
        finally:
            self._lock.release()

    @contextlib.contextmanager
    def _exclusive(self, limit: float):
        """One writer at a time, across threads and processes (the service, the command line)."""
        from service.paths import private_mkdirs
        deadline = time.monotonic() + limit
        with self._held(limit):
            try:
                private_mkdirs(data_dir())
                fd = os.open(data_dir() / ".secrets.lock",
                             os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
            except OSError:
                raise SecretsUnavailable(NOT_SAVED) from None
            try:
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() >= deadline:
                            raise SecretsUnavailable(BUSY) from None
                        time.sleep(0.02)
                    except OSError:
                        raise SecretsUnavailable(NOT_SAVED) from None
                yield
            finally:
                os.close(fd)

    @staticmethod
    def _read() -> dict:
        try:
            fd = os.open(file_path(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:
            raise SecretsUnavailable(DAMAGED) from None
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > _FILE_LIMIT):
                raise SecretsUnavailable(DAMAGED)
            with os.fdopen(os.dup(fd), "rb") as handle:
                raw = handle.read(_FILE_LIMIT + 1)
        finally:
            os.close(fd)
        try:
            data = json.loads(raw)
            if data["version"] != 1 or data["kdf"] != {"name": "scrypt", **_SCRYPT}:
                raise ValueError
            return {"salt": _unb64(data["salt"], 16), "wrap_nonce": _unb64(data["wrap_nonce"], 12),
                    "wrapped": _unb64(data["wrapped"], 48), "nonce": _unb64(data["nonce"], 12),
                    "box": _unb64(data["box"])}
        except (ValueError, KeyError, TypeError, RecursionError):
            raise SecretsUnavailable(DAMAGED) from None

    @staticmethod
    def _header(salt: bytes) -> bytes:
        return b"harbor-secrets-v1:" + salt

    def _open_box(self, data: dict, key: bytes) -> dict[str, dict[str, str]]:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        try:
            plain = AESGCM(key).decrypt(data["nonce"], data["box"],
                                        self._header(data["salt"]) + b":items:" + data["wrapped"])
            items = json.loads(plain)
            if not isinstance(items, dict):
                raise ValueError
            return items
        except (InvalidTag, ValueError, RecursionError):
            raise SecretsUnavailable(DAMAGED) from None

    def _sealed(self, data: dict, key: bytes, items: dict) -> bytes:
        """The whole file's bytes for `items`, under `key` and the wrapping in `data`."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        box = AESGCM(key).encrypt(nonce, json.dumps(items).encode("utf-8"),
                                  self._header(data["salt"]) + b":items:" + data["wrapped"])
        body = {"version": 1, "kdf": {"name": "scrypt", **_SCRYPT}, "salt": _b64(data["salt"]),
                "wrap_nonce": _b64(data["wrap_nonce"]), "wrapped": _b64(data["wrapped"]),
                "nonce": _b64(nonce), "box": _b64(box)}
        raw = json.dumps(body).encode("ascii")
        if len(raw) > _FILE_LIMIT:
            raise SecretsError(FULL)      # _read would refuse it, and everything in it
        return raw

    @staticmethod
    def _replace(raw: bytes) -> None:
        """The file is `raw` from here, or, when this raises, still what it was."""
        from service.paths import private_write_bytes
        private_write_bytes(file_path(), raw)

    @staticmethod
    def _sync_folder() -> None:
        fd = os.open(data_dir(), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(fd)          # the rename itself must survive a power cut
        finally:
            os.close(fd)

    def _write(self, data: dict, key: bytes, items: dict) -> None:
        raw = self._sealed(data, key, items)
        try:
            self._replace(raw)
            self._sync_folder()
        except OSError:
            raise SecretsUnavailable(NOT_SAVED) from None

    def create(self, passphrase: str) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        raw = _new_passphrase(passphrase)
        with self._exclusive(CALL_S):
            if self.present():
                raise SecretsError("Harbor already has an encrypted password file here.")
            salt, key, wrap_nonce = os.urandom(16), os.urandom(32), os.urandom(12)
            wrapped = AESGCM(_passphrase_key(raw, salt)).encrypt(wrap_nonce, key, self._header(salt))
            self._write({"salt": salt, "wrap_nonce": wrap_nonce, "wrapped": wrapped}, key, {})
            self._key, self._salt = key, salt

    def unlock(self, passphrase: str | None = None) -> None:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        raw = _passphrase(passphrase)
        with self._held(CALL_S):
            data = self._read()
            try:
                key = AESGCM(_passphrase_key(raw, data["salt"])).decrypt(
                    data["wrap_nonce"], data["wrapped"], self._header(data["salt"]))
            except InvalidTag:
                key = None
            if key is not None:
                self._open_box(data, key)
                self._key, self._salt = key, data["salt"]
        if key is None:
            _after_wrong()                  # outside the lock, so nobody else waits for it
            raise SecretsLocked(WRONG_PASSPHRASE)
        _after_right()

    def forget(self) -> None:
        with self._held(CALL_S):
            self._key = self._salt = None

    def change(self, old: str, new: str) -> None:
        """The same items under a new passphrase and a new random key, in one atomic replace
        of the file: a passphrase or key learned before opens nothing written after. The old
        passphrase is asked for even while the file is open, and is checked against the file
        on the disk, not against what this run holds. Both slow key derivations run before
        the file's lock is taken; only the unwrap, the write and the check run under it."""
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        old_raw, new_raw = _passphrase(old), _new_passphrase(new)
        if hmac.compare_digest(old_raw, new_raw):
            raise SecretsError(SAME_PASSPHRASE)
        seen = self._read()["salt"]
        salt, key, wrap_nonce = os.urandom(16), os.urandom(32), os.urandom(12)
        with _deriving():                   # one change's pair at a time: 128 MiB each, and no parallel guesses
            old_wrap = _passphrase_key(old_raw, seen)
            new_wrap = _passphrase_key(new_raw, salt)
        wrapped = AESGCM(new_wrap).encrypt(wrap_nonce, key, self._header(salt))
        with self._exclusive(CALL_S):
            data = self._read()
            if data["salt"] != seen:       # changed meanwhile by another process
                with _deriving():          # never waits for the file's lock while held, so no deadlock
                    old_wrap = _passphrase_key(old_raw, data["salt"])
            try:
                old_key = AESGCM(old_wrap).decrypt(data["wrap_nonce"], data["wrapped"],
                                                   self._header(data["salt"]))
            except InvalidTag:
                old_key = None
            if old_key is not None:
                items = self._open_box(data, old_key)
                raw = self._sealed({"salt": salt, "wrap_nonce": wrap_nonce, "wrapped": wrapped}, key, items)
                try:
                    self._replace(raw)
                except OSError:
                    raise SecretsUnavailable(NOT_SAVED) from None     # the old file is still there
                # From here the file on the disk is the new one, whatever else goes wrong.
                self._key, self._salt = key, salt
                try:
                    self._sync_folder()
                    written = self._read()
                    checked = (written["salt"] == salt and self._open_box(written, key) == items
                               and AESGCM(new_wrap).decrypt(written["wrap_nonce"], written["wrapped"],
                                                            self._header(salt)) == key)
                except (OSError, InvalidTag, SecretsError):
                    checked = False
                if not checked:
                    self._key = self._salt = None
                    raise SecretsUnavailable(CHANGE_UNCHECKED)
        if old_key is None:
            _after_wrong()
            raise SecretsLocked(WRONG_PASSPHRASE)
        _after_right()

    def _unlocked(self) -> tuple[dict, bytes, dict]:
        data = self._read()
        if self._key is None or self._salt != data["salt"]:
            raise SecretsLocked(FILE_LOCKED)
        return data, self._key, self._open_box(data, self._key)

    def held(self) -> frozenset[tuple[str, str]]:
        """(service, account) of every value in the file, read from the disk now."""
        with self._held(CALL_S):
            return frozenset((service, account) for service, values in self._unlocked()[2].items()
                             for account, value in values.items() if value)

    def get(self, service, account, *, limit, prompt):
        with self._held(limit):
            value = self._unlocked()[2].get(service, {}).get(account)
            return None if value is None else value.encode("utf-8")

    def set(self, service, account, value, label, *, limit, prompt):
        with self._exclusive(limit):
            data, key, items = self._unlocked()
            items.setdefault(service, {})[account] = value.decode("utf-8")
            self._write(data, key, items)
            if self._unlocked()[2].get(service, {}).get(account) != value.decode("utf-8"):
                raise SecretsUnavailable(NOT_SAVED)

    def delete(self, service, account, *, limit, prompt):
        with self._exclusive(limit):
            data, key, items = self._unlocked()
            if items.get(service, {}).pop(account, None) is not None:
                if not items[service]:
                    del items[service]
                self._write(data, key, items)

    def erase(self, keep: str | None, *, limit: float) -> None:
        """Remove the file, locked or damaged too. With `keep`, that service's items stay in
        it, which takes the passphrase: a locked file raises SecretsLocked and is untouched."""
        with self._exclusive(limit):
            if keep is not None:
                data, key, items = self._unlocked()
                if keep in items:
                    self._write(data, key, {keep: items[keep]})
                    return
            try:
                file_path().unlink(missing_ok=True)
            except OSError:
                raise SecretsUnavailable(LEFT_IN_FILE) from None
            self._key = self._salt = None

    def exists(self, service, account, *, limit):
        with self._held(limit):
            return account in self._unlocked()[2].get(service, {})

    def state(self, *, limit) -> tuple[str, str]:
        with self._held(limit):
            data = self._read()
            if self._key is None or self._salt != data["salt"]:
                return "locked", FILE_LOCKED
        return "ready", "Passwords are kept in an encrypted file, opened with your passphrase."


_KEYRING, _FILE = _Keyring(), _File()

def _real_data_dirs() -> tuple[Path, ...]:
    """Where the person's own file is: what a test run must never open (_File.present)."""
    try:
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:                    # a container with no entry for this user
        return ()
    usual = home / ".local" / "share" / "harbor"
    return (usual, data_dir()) if Path.home() == home else (usual,)


_REAL_DATA_DIRS = _real_data_dirs()


def _store():
    return _FILE if _FILE.present() else _KEYRING


def _limit(prompt: bool) -> tuple[float, bool]:
    if _on_loop():
        return LOOP_S, False
    return (PROMPT_S + CALL_S if prompt else CALL_S), prompt


# --- what everything else calls ---------------------------------------------------------

def get(service: str, account: str, *, prompt: bool = False) -> str | None:
    """The saved value, or None when nothing is saved. Raises SecretsError when the store
    can't say: that is not the same as "nothing saved", so don't ask for a new sign-in."""
    _check_name(service, account)
    limit, prompt = _limit(prompt)
    raw = _store().get(service, account, limit=limit, prompt=prompt)
    try:
        return None if raw is None else raw.decode("utf-8")
    except UnicodeDecodeError:
        raise SecretsUnavailable(DAMAGED) from None


def set(service: str, account: str, value: str, label: str = "", *, prompt: bool = False) -> None:
    """Save a value and confirm it reads back. Returns only then."""
    _check_name(service, account)
    raw = _encode(value)
    limit, prompt = _limit(prompt)
    if not label.startswith("Harbor"):        # how a person finds them in a keyring app
        label = f"Harbor: {label}" if label else "Harbor"
    _store().set(service, account, raw, label, limit=limit, prompt=prompt)


def delete(service: str, account: str, *, prompt: bool = False) -> None:
    """Remove a value. Fine when it was never there; raises when the store can't say."""
    _check_name(service, account)
    limit, prompt = _limit(prompt)
    _store().delete(service, account, limit=limit, prompt=prompt)


def exists(service: str, account: str) -> bool:
    """Whether a value is saved, without reading it. Raises SecretsError like get()."""
    _check_name(service, account)
    return _store().exists(service, account, limit=_limit(False)[0])


async def aget(service: str, account: str, *, prompt: bool = False) -> str | None:
    return await asyncio.to_thread(get, service, account, prompt=prompt)


async def aset(service: str, account: str, value: str, label: str = "", *, prompt: bool = False) -> None:
    await asyncio.to_thread(set, service, account, value, label, prompt=prompt)


async def adelete(service: str, account: str, *, prompt: bool = False) -> None:
    await asyncio.to_thread(delete, service, account, prompt=prompt)


async def aexists(service: str, account: str) -> bool:
    return await asyncio.to_thread(exists, service, account)


_status: tuple[float, dict[str, str]] | None = None


def status(*, fresh: bool = False) -> dict[str, str]:
    """{"backend": "keyring" | "file" | "none", "state": "ready" | "locked" | "setup" |
    "unavailable", "detail": a sentence}. "setup": no keyring here, so the person can
    choose the encrypted file. With it, "leaves": "keyring" when Harbor kept passwords in a
    keyring here before: `detail` then says what the file would hide, and create_file wants
    to be told the person agreed. With "file", "old": "keyring" when the keyring may still hold
    what was saved before the file (forget_keyring removes it). With "keyring", "lost": "yes"
    when what was saved in it is gone. Never raises and never shows a dialog."""
    global _status
    held = _status
    if not fresh and held is not None and time.monotonic() - held[0] < STATUS_CACHE_S:
        return dict(held[1])
    name = "none"
    try:
        store = _store()
        name = store.name
        state, detail = store.state(limit=_limit(False)[0])
        answer = {"backend": name, "state": state, "detail": detail}
        if detail == EMPTIED:
            answer["lost"] = "yes"
        if name == "file" and _keyring_used():
            answer |= {"old": "keyring"} | ({"detail": OLD_IN_KEYRING} if state == "ready" else {})
    except NoKeyring as error:
        answer = {"backend": "none", "state": "setup", "detail": str(error)}
        if _keyring_used():
            answer |= {"detail": LEAVES_KEYRING, "leaves": "keyring"}
    except SecretsLocked as error:
        answer = {"backend": name, "state": "locked", "detail": str(error)}
    except SecretsError as error:
        answer = {"backend": name, "state": "unavailable", "detail": str(error)}
    except Exception as exc:  # noqa: BLE001 - a status question must always get an answer
        log.warning("could not ask the password store for its state (%s)", type(exc).__name__)
        answer = {"backend": name, "state": "unavailable", "detail": DAMAGED if name == "file" else KEYRING_SILENT}
    _status = (time.monotonic(), answer)
    return dict(answer)


_asking: threading.Thread | None = None
NO_ANSWER_YET = "Harbor is waiting for your keyring to answer."


def quick_status(wait: float = 0.2) -> dict[str, str]:
    """status() for a caller that may not wait: the answer if it comes within `wait`, else
    that there is none yet. One question at a time, however often this is called."""
    global _asking
    asking = _asking
    if asking is None or not asking.is_alive():
        asking = _asking = threading.Thread(target=status, name="keyring-status", daemon=True)
        asking.start()
    asking.join(wait)
    held = _status
    if asking.is_alive() or held is None:
        return {"backend": "none", "state": "unavailable", "detail": NO_ANSWER_YET}
    return dict(held[1])


_listeners: list[Callable[[], None]] = []


def on_change(listener: Callable[[], None]) -> None:
    """Call `listener` after an unlock or a change of store, on the thread that made it."""
    if listener not in _listeners:
        _listeners.append(listener)


def _changed() -> None:
    global _status
    _status = None
    for listener in list(_listeners):
        try:
            listener()
        except Exception as exc:  # noqa: BLE001 - one listener must not stop the others
            log.warning("a password-store listener failed (%s)", type(exc).__name__)


def unlock(passphrase: str | None = None) -> dict[str, str]:
    """Unlock the store: the file with its passphrase, the keyring with the desktop's own
    dialog (Harbor never asks for, or sees, the keyring's password)."""
    if _on_loop():
        raise SecretsError("The password store can't be unlocked from here.")
    _store().unlock(passphrase)
    _changed()
    return status(fresh=True)


def create_file(passphrase: str, *, leave_keyring: bool = False) -> dict[str, str]:
    """Start keeping secrets in the encrypted file. Only when there is no keyring: a
    working one already holds what was saved, which the file would hide. When Harbor used
    one here before, only with `leave_keyring`: the person read LEAVES_KEYRING and agreed."""
    if _on_loop():
        raise SecretsError("The password store can't be created from here.")
    if not _FILE.present():
        now = status(fresh=True)
        if now["state"] == "unavailable":
            raise SecretsUnavailable(now["detail"])
        if now["state"] != "setup":
            raise SecretsError("This computer has a keyring, so Harbor keeps your passwords there.")
        if "leaves" in now and not leave_keyring:
            raise SecretsError(LEAVES_KEYRING)
    _FILE.create(passphrase)
    _changed()
    return status(fresh=True)


def change_passphrase(old: str, new: str) -> dict[str, str]:
    """The person's own button: the encrypted file's passphrase from `old` to `new`. Every
    saved password stays; the file stays open in this run. Only for the file: a keyring's
    password is the desktop's."""
    if _on_loop():
        raise SecretsError("The passphrase can't be changed from here.")
    if not _FILE.present():
        raise SecretsError(NO_PASSPHRASE)
    try:
        _FILE.change(old, new)
    finally:
        _changed()
    return status(fresh=True)


def forget_keyring(*, prompt: bool = True) -> str:
    """The person's own button, once the encrypted file is the store: delete from the keyring
    each item the file has too, whichever value is newer. The file must open, and stays shut
    to other writers meanwhile. Any other item is kept, so the only copy of something is never
    deleted. Returns "", or a sentence when something was kept."""
    if not _FILE.present():
        raise SecretsError("Your keyring is where Harbor keeps your passwords, so they stay there.")
    if not _keyring_used():
        return ""
    limit, prompt = _limit(prompt)
    step = "reading the file"
    try:
        _FILE.held()                  # before any dialog: a locked file ends it here
        step = "opening the keyring"
        _KEYRING.open(limit=limit, prompt=prompt)
        step = "waiting for the file"
        with _FILE._exclusive(CALL_S):
            step = "reading the file again"
            held = _FILE.held()
            step = "removing"
            emptied = _KEYRING.erase(lambda *names: names in held, limit=ERASE_S)
            step = "updating the mark"
            if emptied:               # under the lock, with what the file held then
                with contextlib.suppress(OSError):
                    _used_mark().unlink(missing_ok=True)
        step = ""
    except NoKeyring:
        raise SecretsUnavailable(KEYRING_GONE) from None
    except SecretsUnavailable as error:
        # The reset's sentence would ask the person to delete what was kept on purpose.
        if str(error) == LEFT_IN_KEYRING:
            raise SecretsUnavailable(NOT_ALL_REMOVED) from None
        raise
    finally:
        if step:
            log.warning("removing older keyring passwords stopped while %s (%s)", step,
                        type(sys.exc_info()[1]).__name__)
        _changed()                    # some may be gone even when it stopped
    return "" if emptied else KEPT_OLD


def lock() -> None:
    """Forget the file's key for this run. The desktop locks its own keyring."""
    _FILE.forget()
    _changed()


# The encrypted folder outlives a reset, emptied, as on a Mac. Without its key Harbor could
# not open its own folder again (service/linux/vault.py, SERVICE and its fixed place).
VAULT_SERVICE = "com.harbor.assistant.vault"
ERASE_S = 8.0


def _vault_here() -> bool:
    """Whether an encrypted folder whose key must stay is here: its record, or its encrypted
    copy (also one being deleted). Not the folder they sit in, which a turn-off leaves behind,
    sometimes with a note that the old key must never be used again. Yes when that can't be told."""
    folder = Path.home() / ".local" / "share" / "harbor" / "vault"
    for name in ("vault.json", "cipher", "cipher-being-deleted"):
        try:
            os.lstat(folder / name)
            return True
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
    return False


def erase_all() -> list[str]:
    """Reset Harbor: delete everything Harbor saved, whichever part saved it, in the keyring
    and in the file. Only the key of an encrypted folder that is still there stays. Returns a
    sentence for each thing left behind; what could not be reached keeps its mark."""
    left = []
    vault = _vault_here()
    try:
        if _FILE.present():
            _FILE.erase(VAULT_SERVICE if vault else None, limit=ERASE_S)
    except SecretsLocked:
        left.append(LEFT_FOR_VAULT)
    except SecretsError:
        left.append(LEFT_IN_FILE)
    if _keyring_used():
        try:
            if _KEYRING.erase(lambda service, _: not (vault and service == VAULT_SERVICE), limit=ERASE_S):
                _used_mark().unlink(missing_ok=True)
        except (SecretsError, OSError):
            left.append(LEFT_IN_KEYRING)
    _changed()
    return left


# --- the same answers /usr/bin/security gives ---------------------------------------------

NOT_FOUND = 44
UNAVAILABLE = 51


def security_command(args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess:
    """Answer one `security` command line from this store, for code written around the
    Mac's: find-generic-password, with -w for the value, delete-generic-password, and
    `-i` with one add-generic-password on stdin. Exit status 0, 44 (nothing saved) or 51
    (locked, or no store). No process runs and a value is never in `args`."""
    def answer(code: int, out: bytes = b"", err: bytes = b"") -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(["security"], code, out, err)

    words, value = list(args), None
    if words == ["-i"]:
        words = (stdin or b"").decode("ascii", "replace").split()
        if words[:1] != ["add-generic-password"] or "-w" not in words[:-1]:
            return answer(2, err=b"unsupported")
        at = words.index("-w")
        value = words.pop(at + 1)
        words.pop(at)
    elif words[:1] not in (["find-generic-password"], ["delete-generic-password"]):
        return answer(2, err=b"unsupported")
    try:
        service, account = words[words.index("-s") + 1], words[words.index("-a") + 1]
    except (ValueError, IndexError):
        return answer(2, err=b"unsupported")
    try:
        if value is not None:
            set(service, account, value)
            return answer(0)
        if words[0] == "delete-generic-password":
            if not exists(service, account):
                return answer(NOT_FOUND)
            delete(service, account)
            return answer(0)
        if "-w" not in words:
            return answer(0 if exists(service, account) else NOT_FOUND)
        found = get(service, account)
        return answer(NOT_FOUND) if found is None else answer(0, found.encode("utf-8") + b"\n")
    except (SecretsError, RealKeyringRefused, ValueError):
        return answer(UNAVAILABLE, err=b"the password store is locked or unavailable")

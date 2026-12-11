"""Where Harbor keeps passwords, keys and tokens on Linux.

Two places, never both at once, and never a plain file:

- the desktop's keyring, through the Secret Service on the session bus (GNOME Keyring,
  KWallet, KeePassXC, oo7);
- an encrypted file, `$XDG_DATA_HOME/harbor/secrets.v1`, opened with a passphrase the
  person types. It exists only after the person asked for it (create_file), and while it
  exists it is the store: Harbor never looks in one place and then quietly in the other,
  so a secret is never in two places or lost between them.

With neither usable, saving fails with a sentence that can be shown as it is. A caller
must pass that on, not write the secret somewhere else.

What this does not protect against: any program running as the person can ask the Linux
keyring for any item, as any program of the same Mac user can run `security`. Harbor's own
sandboxed commands are the exception: they cannot reach the session bus (linux/jail).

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
import stat
import subprocess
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


NO_STORE = ("Harbor found no keyring to keep your passwords in. Set a passphrase in Settings "
            "to keep them in an encrypted file instead.")
KEYRING_LOCKED = "Your keyring is locked. Unlock it in Settings, then try again."
FILE_LOCKED = "Harbor's saved passwords are locked. Enter your passphrase in Settings to unlock them."
KEYRING_SILENT = "Your keyring didn't answer. Check that it is running, then try again."
DISMISSED = "The keyring stayed locked, so nothing was saved or read."
WRONG_PASSPHRASE = "That passphrase didn't open Harbor's saved passwords."
DAMAGED = ("The file that holds Harbor's saved passwords can't be read. It may be damaged, "
           "or other people may have access to it.")
NOT_SAVED = "The password could not be saved."
BAD_VALUE = "That password is empty or too long to save."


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
    """A real session bus was refused, because a test is running."""


def _real_connect():
    # A test must never reach the keyring of the person running it. Tests put their own
    # stand-in in CONNECT; the live check in CI does so too, on a bus it started itself.
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("HARBOR_KEYCHAIN_LEGACY") == "off":
        raise RealKeyringRefused("secrets: a real session bus is refused here")
    import secretstorage
    return secretstorage.dbus_init()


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
        """One connection for one operation, cut off after `limit` seconds. SecretStorage
        waits for a reply for ever, and a provider that stops answering must not hold a
        thread: shutting the socket ends the wait."""
        import secretstorage
        from jeepney import DBusErrorResponse
        if not self._lock.acquire(timeout=limit):
            raise SecretsUnavailable(KEYRING_SILENT)
        connection, timer, cut = None, None, threading.Event()
        try:
            try:
                try:
                    connection = CONNECT()
                except (FileNotFoundError, ConnectionRefusedError):
                    # No session bus at all (SSH, a minimal window manager): no keyring,
                    # not one that went quiet. Any other failure may pass, so it must not
                    # offer the file, which would hide what the keyring holds.
                    raise SecretsUnavailable(NO_STORE) from None
                sock = getattr(connection, "sock", None)

                def stop():
                    cut.set()
                    with contextlib.suppress(OSError):
                        sock.shutdown(2)
                if sock is not None:
                    timer = threading.Timer(limit, stop)
                    timer.daemon = True
                    timer.start()
                if not secretstorage.check_service_availability(connection):
                    raise SecretsUnavailable(NO_STORE)
                yield connection
            except SecretsError:
                raise
            except secretstorage.SecretServiceNotAvailableException:
                raise SecretsUnavailable(KEYRING_SILENT if cut.is_set() else NO_STORE) from None
            except secretstorage.LockedException:
                raise SecretsLocked(KEYRING_LOCKED) from None
            except secretstorage.PromptDismissedException:
                raise SecretsLocked(DISMISSED) from None
            except (secretstorage.SecretStorageException, DBusErrorResponse, OSError, EOFError,
                    TimeoutError, ValueError, AssertionError, RuntimeError) as exc:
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
    def _collection(connection, *, prompt: bool):
        """The default collection, unlocked. Never the "session" one, which forgets
        everything at logout. None when the keyring has no default collection yet and no
        dialog may be shown: then nothing can have been saved in it."""
        import secretstorage
        try:
            collection = secretstorage.Collection(connection)
        except secretstorage.ItemNotFoundException:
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
            return bytes(item.get_secret())

    def set(self, service, account, value, label, *, limit, prompt):
        with self._bus(limit) as bus:
            collection = self._collection(bus, prompt=prompt)
            if collection is None:
                raise SecretsLocked(KEYRING_LOCKED)
            item = collection.create_item(label, self._attributes(service, account), value, replace=True)
            if not hmac.compare_digest(bytes(item.get_secret()), value):
                raise SecretsUnavailable(NOT_SAVED)

    def delete(self, service, account, *, limit, prompt):
        with self._bus(limit) as bus:
            collection = self._collection(bus, prompt=prompt)
            if collection is not None:
                for item in list(collection.search_items(self._attributes(service, account))):
                    item.delete()

    def exists(self, service, account, *, limit):
        with self._bus(limit) as bus:
            import secretstorage
            try:
                collection = secretstorage.Collection(bus)
            except secretstorage.ItemNotFoundException:
                return False
            # A locked collection can still be searched by attribute.
            return any(True for _ in collection.search_items(self._attributes(service, account)))

    def unlock(self, passphrase=None):
        with self._bus(PROMPT_S + CALL_S) as bus:
            self._collection(bus, prompt=True)

    def state(self, *, limit) -> tuple[str, str]:
        import secretstorage
        with self._bus(limit) as bus:
            try:
                if secretstorage.Collection(bus).is_locked():
                    return "locked", KEYRING_LOCKED
            except secretstorage.ItemNotFoundException:
                return "locked", "Your keyring has not been set up yet. Choose Unlock to set it up."
        return "ready", "Passwords are kept in your desktop's keyring."


# --- the encrypted file ---------------------------------------------------------------

# scrypt at 128 MiB, about a third of a second on a laptop. These are the only settings
# read back: a file that names weaker or enormous ones is refused, not obeyed.
_SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}
_FILE_LIMIT = 4 * 1024 * 1024
MIN_PASSPHRASE = 10
MAX_PASSPHRASE_BYTES = 1024


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _unb64(text, size: int | None = None) -> bytes:
    raw = base64.b64decode(text, validate=True)
    if size is not None and len(raw) != size:
        raise ValueError
    return raw


def _passphrase(value) -> bytes:
    raw = value.encode("utf-8") if isinstance(value, str) else b""
    if not raw or len(raw) > MAX_PASSPHRASE_BYTES:
        raise SecretsError(WRONG_PASSPHRASE)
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
        return os.path.lexists(file_path())

    @contextlib.contextmanager
    def _exclusive(self):
        """One writer at a time across processes (the service, the command line)."""
        from service.paths import private_mkdirs
        private_mkdirs(data_dir())
        fd = os.open(data_dir() / ".secrets.lock",
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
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
        except (ValueError, KeyError, TypeError):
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
        except (InvalidTag, ValueError):
            raise SecretsUnavailable(DAMAGED) from None

    def _write(self, data: dict, key: bytes, items: dict) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from service.paths import private_write_bytes
        nonce = os.urandom(12)
        box = AESGCM(key).encrypt(nonce, json.dumps(items).encode("utf-8"),
                                  self._header(data["salt"]) + b":items:" + data["wrapped"])
        body = {"version": 1, "kdf": {"name": "scrypt", **_SCRYPT}, "salt": _b64(data["salt"]),
                "wrap_nonce": _b64(data["wrap_nonce"]), "wrapped": _b64(data["wrapped"]),
                "nonce": _b64(nonce), "box": _b64(box)}
        try:
            private_write_bytes(file_path(), json.dumps(body).encode("ascii"))
            fd = os.open(data_dir(), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(fd)      # the rename itself must survive a power cut
            finally:
                os.close(fd)
        except OSError:
            raise SecretsUnavailable(NOT_SAVED) from None

    def create(self, passphrase: str) -> None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        raw = _passphrase(passphrase)
        if len(passphrase) < MIN_PASSPHRASE:
            raise SecretsError(f"Choose a passphrase of at least {MIN_PASSPHRASE} characters.")
        with self._lock, self._exclusive():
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
        with self._lock:
            data = self._read()
            try:
                key = AESGCM(_passphrase_key(raw, data["salt"])).decrypt(
                    data["wrap_nonce"], data["wrapped"], self._header(data["salt"]))
            except InvalidTag:
                raise SecretsLocked(WRONG_PASSPHRASE) from None
            self._open_box(data, key)
            self._key, self._salt = key, data["salt"]

    def forget(self) -> None:
        with self._lock:
            self._key = self._salt = None

    def _unlocked(self) -> tuple[dict, bytes, dict]:
        data = self._read()
        if self._key is None or self._salt != data["salt"]:
            raise SecretsLocked(FILE_LOCKED)
        return data, self._key, self._open_box(data, self._key)

    def get(self, service, account, *, limit, prompt):
        with self._lock:
            value = self._unlocked()[2].get(service, {}).get(account)
            return None if value is None else value.encode("utf-8")

    def set(self, service, account, value, label, *, limit, prompt):
        with self._lock, self._exclusive():
            data, key, items = self._unlocked()
            items.setdefault(service, {})[account] = value.decode("utf-8")
            self._write(data, key, items)
            if self._unlocked()[2].get(service, {}).get(account) != value.decode("utf-8"):
                raise SecretsUnavailable(NOT_SAVED)

    def delete(self, service, account, *, limit, prompt):
        with self._lock, self._exclusive():
            data, key, items = self._unlocked()
            if items.get(service, {}).pop(account, None) is not None:
                if not items[service]:
                    del items[service]
                self._write(data, key, items)

    def exists(self, service, account, *, limit):
        with self._lock:
            return account in self._unlocked()[2].get(service, {})

    def state(self, *, limit) -> tuple[str, str]:
        with self._lock:
            data = self._read()
            if self._key is None or self._salt != data["salt"]:
                return "locked", FILE_LOCKED
        return "ready", "Passwords are kept in an encrypted file, opened with your passphrase."


_KEYRING, _FILE = _Keyring(), _File()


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
    _store().set(service, account, raw, label or "Harbor", limit=limit, prompt=prompt)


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
    choose the encrypted file. Never raises and never shows a dialog."""
    global _status
    held = _status
    if not fresh and held is not None and time.monotonic() - held[0] < STATUS_CACHE_S:
        return dict(held[1])
    store = _store()
    try:
        state, detail = store.state(limit=_limit(False)[0])
        answer = {"backend": store.name, "state": state, "detail": detail}
    except SecretsLocked as error:
        answer = {"backend": store.name, "state": "locked", "detail": str(error)}
    except SecretsError as error:
        missing = store is _KEYRING and str(error) == NO_STORE
        answer = {"backend": "none" if missing else store.name,
                  "state": "setup" if missing else "unavailable", "detail": str(error)}
    except Exception as exc:  # noqa: BLE001 - a status question must always get an answer
        log.warning("could not ask the password store for its state (%s)", type(exc).__name__)
        answer = ({"backend": "none", "state": "setup", "detail": NO_STORE} if store is _KEYRING
                  else {"backend": store.name, "state": "unavailable", "detail": DAMAGED})
    _status = (time.monotonic(), answer)
    return dict(answer)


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


def create_file(passphrase: str) -> dict[str, str]:
    """Start keeping secrets in the encrypted file. Only when there is no keyring: a
    working one already holds what was saved, which the file would hide."""
    if _on_loop():
        raise SecretsError("The password store can't be created from here.")
    if not _FILE.present() and status(fresh=True)["state"] != "setup":
        raise SecretsError("This computer has a keyring, so Harbor keeps your passwords there.")
    _FILE.create(passphrase)
    _changed()
    return status(fresh=True)


def lock() -> None:
    """Forget the file's key for this run. The desktop locks its own keyring."""
    _FILE.forget()
    _changed()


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

"""Harbor's encrypted vault on Linux (service/linux/vault.py), with a stand-in for gocryptfs.

The stand-in keeps the real programs' rules that matter here (exit statuses, a wrong master
key that "works" and shows nothing, 2.4.0 ignoring `-init -masterkey`) and turns a mount into
a folder moved onto ~/.moe. Invented data and temporary homes only, never ~/.moe. The real
programs are checked by linux/jail/vault_live_check.py.
"""
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys

import pytest

from service import hostplatform
from service import vault as shared
from service.linux import vault as V

FIXED_TIME = 1_700_000_000
DATA = {"profile.json": b'{"name": "Invented Person"}', "memory/notes.db": b"\x00invented\xff" * 900,
        "memory/empty": b"", "logs/service.log": b"nothing happened\n",
        "a name with spaces é.txt": b"accents"}
MODEL = b"invented weights" * 50


class Crash(BaseException):
    """The power going out. Not an Exception, so nothing in the vault can catch it."""


class Counter:
    """Every action of the vault, in order. Stops before or after the chosen one."""

    def __init__(self):
        self.names, self.stop_at, self.after = [], None, False

    def __call__(self, name, act):
        self.names.append(name)
        here = self.stop_at == len(self.names)
        if here and not self.after:
            raise Crash(name)
        try:
            return act()
        finally:
            if here:        # also after one that failed
                raise Crash(name)


class CountingFiles(V.Files):
    def __init__(self, world):
        self.world, self.space = world, 1 << 50

    def free(self, path):
        return self.space

    def sync(self):         # the real one would flush every disk of the machine running this
        self.world.count("sync", lambda: None)


def _counted(name):
    def method(self, *args, **options):
        what = f"{name} {os.path.basename(str(args[0]))}"
        return self.world.count(what, lambda: getattr(V.Files, name)(self, *args, **options))
    return method


for _name in ("mkdir", "rename", "unlink", "rmdir", "write_new", "symlink", "copy_file", "set_details", "fsync"):
    setattr(CountingFiles, _name, _counted(_name))


class Store:
    """service.linux.secrets, in memory."""

    class SecretsError(Exception):
        pass

    def __init__(self, count):
        self.items, self.count, self.broken, self.forgets = {}, count, set(), False

    def _do(self, name, act):
        if name in self.broken:
            raise self.SecretsError("Your saved passwords are locked.")
        return self.count(f"key {name}", act)

    def get(self, service, account):
        return self._do("get", lambda: self.items.get((service, account)))

    def set(self, service, account, value, label=""):
        self._do("set", lambda: None if self.forgets else self.items.__setitem__((service, account), value))

    def delete(self, service, account):
        self._do("delete", lambda: self.items.pop((service, account), None))

    def status(self, fresh=False):
        return {"backend": "keyring", "state": "ready", "detail": "Ready."}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def escape(path):
    return "".join(f"\\{ord(c):03o}" if c in " \t\n\\" else c for c in str(path))


class Programs:
    """gocryptfs 2.4.0 and fusermount3. A vault's files live in cipher/store-<master key's
    hash>, which a mount moves onto the mount point."""

    def __init__(self, world):
        self.world, self.calls, self.busy = world, [], 0
        self.missing, self.flags, self.fail, self.version = set(), sorted(V.FORMAT), {}, "v2.4.0"

    def find(self, name):
        return None if name in self.missing else f"/usr/bin/{name}"

    def run(self, argv, stdin=None, *, timeout=120, want_output=False):
        self.calls.append(list(argv))
        program = os.path.basename(argv[0])
        if "-version" in argv:
            return 0, f"gocryptfs {self.version}; go-fuse v2.3.0; 2024-01-01 go1.22 linux/amd64\n"
        if program == "fusermount3":
            return self.world.count("unmount", lambda: self._unmount(argv)), ""
        kind = next((k for k in ("-init", "-passwd") if k in argv), "mount")
        if kind in self.fail:
            return self.fail[kind], ""
        lines = (stdin or b"").decode().split("\n")
        return self.world.count(f"gocryptfs {kind}", lambda: getattr(self, "_" + kind.strip("-"))(argv, lines)), ""

    def _init(self, argv, lines):
        cipher = Path(argv[-1])
        if os.listdir(cipher):
            return 6
        # -masterkey is not looked at, as in 2.4.0: the master key is a random one.
        conf = {"FeatureFlags": self.flags, "password": sha(lines[0]), "master": sha(os.urandom(8).hex())}
        (cipher / "gocryptfs.conf").write_text(json.dumps(conf))
        (cipher / "gocryptfs.diriv").write_bytes(b"i" * 16)
        return 0

    def _passwd(self, argv, lines):
        assert "-masterkey=stdin" in argv
        conf = Path(argv[-1]) / "gocryptfs.conf"
        os.link(conf, f"{conf}.bak")
        new = {**json.loads(conf.read_text()), "password": sha(lines[1]), "master": sha(lines[0])}
        conf.unlink()
        conf.write_text(json.dumps(new))
        return 0

    def _mount(self, argv, lines):
        world, cipher, home = self.world, Path(argv[-2]), Path(argv[-1])
        if os.listdir(home):
            return 10
        if "-masterkey=stdin" in argv:
            master = sha(lines[0])
        else:
            try:
                conf = json.loads((cipher / "gocryptfs.conf").read_text())
            except (OSError, ValueError):
                return 23
            if conf["password"] != sha(lines[0]):
                return 12
            master = conf["master"]
        world.mount(cipher, f"store-{master[:16]}", read_only="-ro" in argv)
        return 0

    def _unmount(self, argv):
        assert "-z" not in argv or self.world.dead, "forced an unmount of a vault that answers"
        if self.busy and not self.world.dead:
            self.busy -= 1
            return 1
        self.world.unmount()
        return 0


class World:
    def __init__(self, tmp_path):
        self.user = tmp_path / "invented user"
        self.user.mkdir()
        self.home = self.user / ".moe"
        support = self.user / ".local" / "share" / "harbor" / "vault"
        self.layout = V.Layout(self.home, support)
        self.mountinfo, self.under = tmp_path / "mountinfo", tmp_path / "bare mount point"
        self.mounted, self.dead, self.before = None, False, None
        self.count = Counter()
        self.store, self.programs, self.files = Store(self.count), Programs(self), CountingFiles(self)
        self.in_use = None
        self._table()

    # what the kernel does
    def _table(self, kind="fuse.gocryptfs", source=None):
        lines = ["22 1 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw"]
        if self.mounted or source:
            where = escape(os.path.realpath(self.user) + "/.moe")
            lines.append(f"99 22 0:50 / {where} rw,nosuid,nodev - {kind} {escape(source or self.layout.cipher)} rw")
        self.mountinfo.write_text("\n".join(lines) + "\n")

    def mount(self, cipher, name, read_only):
        store = cipher / name
        if not store.exists():
            store.mkdir(mode=0o700)
        self.before = snapshot(store) if read_only else None
        os.rename(self.home, self.under)
        os.rename(store, self.home)
        self.mounted = store
        self._table()

    def unmount(self):
        if self.mounted:
            if self.before is not None:
                assert snapshot(self.home) == self.before, "wrote to a read-only mount"
            os.rename(self.home, self.mounted)
            os.rename(self.under, self.home)
            if not os.listdir(self.mounted) and self.before is not None:
                self.mounted.rmdir()
            self.mounted, self.dead, self.before = None, False, None
            self._table()

    reboot = unmount

    def ask(self, home):
        """A dead mount answers this with an error. Everything else about it still looks well here,
        as it does for a moment on a real one, from what the kernel remembers."""
        if self.dead and Path(home) == self.home:
            raise OSError(errno.ENOTCONN, "Transport endpoint is not connected")

    # what a test does
    def vault(self):
        return V.Vault(self.layout, V.Keys(self.store), self.programs, self.files, sleep=lambda _: None,
                       mountinfo=self.mountinfo, users=lambda _: self.in_use, available=lambda: (True, ""),
                       running=lambda _: False, applies=lambda: True)

    def fill(self, models=True):
        for name, data in {**DATA, **({"engine/models/one/weights.bin": MODEL} if models else {})}.items():
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        os.symlink("profile.json", self.home / "link")
        os.symlink("/nowhere/at all", self.home / "dangling")
        (self.home / "locked").mkdir()
        (self.home / "locked" / "key.pem").write_bytes(b"invented")
        os.chmod(self.home / "locked" / "key.pem", 0o400)
        os.chmod(self.home / "profile.json", 0o640)
        os.utime(self.home / "profile.json", (FIXED_TIME, FIXED_TIME))
        os.chmod(self.home / "locked", 0o500)
        os.utime(self.home / "memory", (FIXED_TIME, FIXED_TIME))
        os.chmod(self.home, 0o700)

    def launch(self, typed=None):
        """A launch whose window showed the person the request waiting, if any, and they said yes."""
        vault = self.vault()
        vault.prepare(typed, agreed=vault.status()["pending"])

    def turn_on(self):
        self.vault().request(on=True)
        self.vault().prepare(agreed="on")
        assert self.record()["state"] == "active", self.vault().last_problem()

    def turn_off(self):
        self.vault().request(on=False)
        self.vault().prepare(agreed="off")

    def record(self):
        try:
            return json.loads(self.layout.state.read_text())
        except FileNotFoundError:
            return None

    def key(self):
        return self.store.items.get((V.SERVICE, V.ACCOUNT))


def snapshot(root, *, times=False):
    found = {}
    for path, info in V.list_tree(Path(root), V.HOUSEKEEPING).items():
        full = Path(root) / path
        if stat.S_ISLNK(info.st_mode):
            body = os.readlink(full)
        else:
            body = full.read_bytes() if stat.S_ISREG(info.st_mode) else None
        found[path] = (stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), body) + (
            (int(info.st_mtime),) if times else ())
    return found


def personal(tree):
    """Without the models, which move on their own."""
    return {path: what for path, what in tree.items() if path != "engine" and not path.startswith("engine/")}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    made = World(tmp_path)
    monkeypatch.setattr(V, "ask", made.ask)
    made.home.mkdir(mode=0o700)
    made.fill()
    yield made
    for folder, _, _ in os.walk(tmp_path):      # so pytest can clear the read-only ones
        os.chmod(folder, 0o700)


# --- on, off, launch and quit ----------------------------------------------------------------

def test_nothing_happens_until_it_is_asked_for(world):
    world.launch()
    assert world.vault().close()
    assert not world.layout.support.parent.exists() and not world.programs.calls
    assert world.vault().status() == {"state": "off", "open": False, "problem": None, "can_turn_on": True,
                                      "can_turn_off": False, "pending": None,
                                      "models": str(world.home / V.MODELS)}


def test_turning_on_moves_everything_in_and_leaves_no_plain_copy(world):
    before = snapshot(world.home, times=True)
    world.turn_on()
    assert world.vault().is_unlocked()
    after = snapshot(world.home, times=True)
    assert personal(after) == personal(before)
    assert (world.layout.engine / "models/one/weights.bin").read_bytes() == MODEL
    assert not (world.home / V.MODELS).exists()
    assert not world.layout.staging.exists() and "erase_pending" not in world.record()
    assert not (world.layout.cipher / "gocryptfs.conf.bak").exists()
    assert world.record()["engine"] == str(world.layout.engine)     # shared.models_dir reads this
    status = world.vault().status()
    assert status["open"] and status["can_turn_off"] and not status["can_turn_on"] and status["problem"] is None


def test_quit_closes_it_and_the_next_launch_opens_it(world):
    world.turn_on()
    inside = snapshot(world.home)
    assert world.vault().close() and os.listdir(world.home) == []
    assert not world.vault().is_unlocked()
    world.launch()
    assert snapshot(world.home) == inside


def test_turning_off_brings_everything_back_and_deletes_the_vault_and_its_key(world):
    before = snapshot(world.home, times=True)
    world.turn_on()
    (world.home / "memory" / "later").write_bytes(b"written in the vault")
    world.turn_off()
    after = snapshot(world.home, times=True)
    assert after.pop("memory/later")[2] == b"written in the vault"
    changed = {path for path in before if before[path][:3] != after[path][:3]}
    assert after.keys() == before.keys() and not changed
    assert after["profile.json"][3] == FIXED_TIME
    assert world.record() is None and world.key() is None and not world.mounted
    assert not world.layout.cipher.exists() and not world.layout.returning.exists()
    assert world.vault().status()["can_turn_on"] and world.vault().last_problem() is None


def test_it_can_be_turned_on_again_with_a_new_key(world):
    world.turn_on()
    first = world.key()
    world.turn_off()
    world.turn_on()
    assert world.key() and world.key() != first


def test_an_empty_or_missing_folder_can_become_the_vault(world):
    world.vault()._remove_tree(world.home)
    world.turn_on()
    assert world.vault().is_unlocked()
    world.turn_off()
    assert os.listdir(world.home) == [] and world.record() is None


def test_the_recovery_key_is_checked_before_the_plain_copy_goes(world):
    """Turning on compares the files through a mount made from the key alone."""
    world.turn_on()
    names = world.count.names
    calls = [c for c in world.programs.calls if "-masterkey=stdin" in c and "-passwd" not in c]
    assert len(calls) == 1 and "-ro" in calls[0]
    assert names.index("rmdir .moe-vault-migrating") > max(i for i, n in enumerate(names) if n == "gocryptfs mount")


def test_init_is_never_given_the_master_key(world):
    """2.4.0 takes the option and ignores it: the recovery key would recover nothing."""
    world.turn_on()
    init = next(c for c in world.programs.calls if "-init" in c)
    assert not any("masterkey" in part for part in init)


# --- the key -------------------------------------------------------------------------------------

def test_the_recovery_key_opens_it_with_the_saved_key_and_the_config_both_gone(world):
    world.turn_on()
    written_down, inside = world.vault().recovery_key(), snapshot(world.home)
    assert world.vault().close()
    world.store.items.clear()
    (world.layout.cipher / "gocryptfs.conf").unlink()
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "key_missing" and error.value.recovery_helps and not world.mounted
    world.launch(written_down.lower().replace("-", " "))
    assert snapshot(world.home) == inside and V.recovery_form(world.key()) == written_down


@pytest.mark.parametrize("lose_config", (False, True))
@pytest.mark.parametrize("typed", ("0" * 64, "not a key", ""))
def test_a_wrong_key_opens_nothing_changes_nothing_and_is_not_saved(world, typed, lose_config):
    world.turn_on()
    right = world.key()
    assert world.vault().close()
    if lose_config:
        (world.layout.cipher / "gocryptfs.conf").unlink()
    before = snapshot(world.layout.cipher)
    with pytest.raises(V.VaultError) as error:
        world.launch(typed)
    assert error.value.code == "wrong_key" and error.value.recovery_helps
    assert not world.mounted and snapshot(world.layout.cipher) == before and world.key() == right


def test_a_typed_key_that_cannot_be_saved_still_opens_it(world):
    world.turn_on()
    typed = world.vault().recovery_key()
    world.vault().close()
    world.store.broken = {"get", "set"}
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "key_unreadable"
    world.launch(typed)
    assert world.vault().is_unlocked() and world.vault().last_problem() == V.UNSAVED


def test_a_key_that_does_not_read_back_stops_turning_on(world):
    before = snapshot(world.home)
    world.store.forgets = True
    world.vault().request(on=True)
    world.launch()
    assert "couldn't read back" in world.vault().last_problem()
    assert snapshot(world.home) == before and world.record() is None and not world.layout.cipher.exists()


def test_a_key_the_turn_off_could_not_delete_is_never_used_again(world):
    world.turn_on()
    old = world.key()
    world.store.broken = {"delete"}
    world.turn_off()
    assert world.record() is None and world.key() == old and world.layout.fresh_key.exists()
    world.store.broken = set()
    world.turn_on()
    assert world.key() != old and not world.layout.fresh_key.exists()


def test_the_key_is_in_no_argument_output_error_or_file(world, capfd, caplog):
    world.turn_on()
    key = world.key()
    world.vault().close()
    world.launch()
    for typed in ("0" * 64, key[:-1] + ("0" if key[-1] != "0" else "1")):
        world.vault().close()
        with pytest.raises(V.VaultError) as error:
            world.launch(typed)
        assert typed not in str(error.value) + repr(error.value)
    world.launch()
    print(json.dumps(world.vault().status()), world.record())
    spellings = [key, key.upper(), V.recovery_form(key), key[:16], key.upper()[:16]]
    said = "".join(capfd.readouterr()) + caplog.text + json.dumps(world.programs.calls)
    assert not any(text in said for text in spellings)
    world.vault().close()
    assert not any(text in "".join(os.environ.values()) for text in spellings)
    checked = 0
    for folder, _, names in os.walk(world.user.parent):
        for name in names:
            path = Path(folder, name)
            if not path.is_symlink():
                checked += 1
                body = path.read_bytes()
                assert not any(text.encode() in body for text in spellings), path
                assert bytes.fromhex(key) not in body
    assert checked > 5


def test_a_program_is_run_with_nothing_of_ours_around_it(monkeypatch):
    """The real Runner: no variable, descriptor or folder of Harbor's reaches the program."""
    monkeypatch.setenv("HARBOR_INVENTED", "must not travel")
    read, write = os.pipe()
    os.set_inheritable(write, True)
    code = ("import os,sys,json; o=[]\nfor n in range(3,64):\n try: os.fstat(n); o.append(n)\n except OSError: pass\n"
            "print(json.dumps([sorted(os.environ), os.getcwd(), o, sys.stdin.readline()]))")
    try:
        status, out = V.Runner().run([sys.executable, "-I", "-c", code], b"line\n", want_output=True)
    finally:
        os.close(read), os.close(write)
    names, folder, descriptors, line = json.loads(out)
    assert status == 0 and folder == "/" and descriptors == [] and line == "line\n"
    assert not any("HARBOR" in name for name in names) and {"PATH", "LANG"} <= set(names)
    assert V.Runner().run(["/nowhere/at-all"]) == (-1, "")
    assert V.Runner().run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.2)[0] == -1


class SecretsLocked(Store.SecretsError):
    pass


class SecretsUnavailable(Store.SecretsError):
    pass


CANNOT_TELL = (SecretsLocked("Your keyring is locked."), SecretsUnavailable("Your keyring isn't there right now."))


def cannot_tell(world, monkeypatch, error, *names):
    def refuse(*_, **__):
        raise error
    for name in names:
        monkeypatch.setattr(world.store, name, refuse, raising=False)


@pytest.mark.parametrize("error", CANNOT_TELL, ids=("locked", "unavailable"))
def test_a_store_that_cannot_tell_is_never_taken_for_no_key_when_turning_on(world, monkeypatch, error):
    """There may be a key: no new one, nothing encrypted, nothing deleted."""
    world.store.items[V.SERVICE, V.ACCOUNT] = old = "ab" * 32
    before, made = snapshot(world.home), []
    cannot_tell(world, monkeypatch, error, "get", "exists", "delete")
    monkeypatch.setattr(V, "new_key", lambda: made.append(1) or "cd" * 32)
    world.vault().request(on=True)
    world.launch()
    assert str(error) in world.vault().last_problem()
    assert not made and world.key() == old and world.record() is None and not world.layout.cipher.exists()
    assert snapshot(world.home) == before and "key set" not in world.count.names


@pytest.mark.parametrize("error", CANNOT_TELL, ids=("locked", "unavailable"))
def test_a_store_that_cannot_tell_at_launch_changes_nothing(world, monkeypatch, error):
    """Even with a turn-off asked for: the vault, its key, its record and the request all stay."""
    world.turn_on()
    inside, key, record = snapshot(world.home), world.key(), world.record()
    world.vault().close()
    encrypted = snapshot(world.layout.cipher)
    world.vault().request(on=False)
    with monkeypatch.context() as patch:
        cannot_tell(world, patch, error, "get", "exists", "delete")
        with pytest.raises(V.VaultError) as refused:
            world.launch()
    assert refused.value.code == "key_unreadable" and refused.value.recovery_helps
    assert world.key() == key and world.record() == record and world.layout.turn_off.exists()
    assert snapshot(world.layout.cipher) == encrypted and not world.mounted and os.listdir(world.home) == []
    world.layout.turn_off.unlink()
    world.launch()
    assert snapshot(world.home) == inside


@pytest.mark.parametrize("error", CANNOT_TELL, ids=("locked", "unavailable"))
def test_a_key_that_may_still_be_there_after_a_turn_off_is_not_used_again(world, monkeypatch, error):
    world.turn_on()
    old = world.key()
    with monkeypatch.context() as patch:
        cannot_tell(world, patch, error, "delete")
        world.turn_off()
    assert world.record() is None and world.key() == old and world.layout.fresh_key.exists()
    world.turn_on()
    assert world.key() != old


# --- what counts as open -----------------------------------------------------------------------------

def test_a_planted_marker_in_a_plain_folder_is_not_an_open_vault(world):
    world.turn_on()
    world.vault().close()
    (world.home / V.MARKER).write_text("planted")
    assert not world.vault().is_unlocked()
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "stray" and (world.home / V.MARKER).read_text() == "planted"


@pytest.mark.parametrize("kind,source", (("fuse.gocryptfs", "/somewhere/else"), ("ext4", None), ("fuse.sshfs", None)))
def test_another_mount_on_the_folder_is_not_the_vault_and_is_left_alone(world, kind, source):
    world.turn_on()
    world.vault().close()
    (world.home / V.MARKER).write_text("planted")
    world._table(kind, source or str(world.layout.cipher))
    calls = len(world.programs.calls)
    assert world.vault().mounted() == "other" and not world.vault().is_unlocked()
    with pytest.raises(V.VaultError, match="Something else is mounted"):
        world.launch()
    assert len(world.programs.calls) == calls


def test_the_service_asks_the_mount_table(world, monkeypatch):
    """service/vault.py on Linux: an ordinary mount with a marker is not enough."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(V, "MOUNTINFO", world.mountinfo)
    monkeypatch.setattr(os.path, "ismount", lambda _: True)
    world.turn_on()
    record = shared.read_state(world.user)
    assert record["state"] == "active" and shared.state_path(world.user) == world.layout.state
    assert shared.is_unlocked(record, world.user) and shared.locked_reason(world.user) is None
    world.vault().close()
    (world.home / V.MARKER).write_text("planted")
    assert not shared.is_unlocked(record, world.user) and shared.locked_reason(world.user)
    world.mountinfo.unlink()
    assert not shared.is_unlocked(record, world.user)


def test_a_dead_mount_is_cleared_and_opened_again(world):
    world.turn_on()
    inside = snapshot(world.home)
    world.dead = True
    assert world.vault().mounted() == "dead"
    world.launch()
    assert snapshot(world.home) == inside
    assert [c for c in world.programs.calls if "-z" in c]


@pytest.mark.parametrize("number", (errno.ENOTCONN, errno.ECONNABORTED))
def test_a_dead_mount_is_open_to_nobody(world, monkeypatch, number):
    """Its marker can still be looked up for a moment, from the kernel's memory."""
    world.turn_on()
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(V, "MOUNTINFO", world.mountinfo)
    record = shared.read_state(world.user)
    assert shared.is_unlocked(record, world.user) and shared.locked_reason(world.user) is None

    def dead(home):
        raise OSError(number, "gone")
    monkeypatch.setattr(V, "ask", dead)
    assert (world.home / V.MARKER).is_file()
    assert not V.is_open(world.home, world.layout.cipher)
    assert not shared.is_unlocked(record, world.user) and shared.locked_reason(world.user)
    assert world.vault().mounted() == "dead" and not world.vault().is_unlocked()
    status = world.vault().status()
    assert not status["open"] and not status["can_turn_off"]


def test_a_busy_vault_is_tried_again_and_never_forced(world):
    world.turn_on()
    world.programs.busy = 3
    assert world.vault().close()
    world.launch()
    world.programs.busy = 99
    assert not world.vault().close()
    assert world.mounted and world.vault().last_problem() == V.STAYED_OPEN
    assert not [c for c in world.programs.calls if "-z" in c]
    world.programs.busy = 0
    world.launch()
    assert world.vault().close() and world.vault().last_problem() is None


def test_files_written_while_it_was_locked_are_never_hidden_or_erased(world):
    world.turn_on()
    world.vault().close()
    (world.home / "stray.txt").write_text("mine")
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "stray" and (world.home / "stray.txt").read_text() == "mine"


@pytest.mark.parametrize("damage", ("not json", '{"state": "active"}', "[]",
                                    '{"schema_version": 1, "state": "off", "mountpoint": "/another"}'))
def test_a_record_that_cannot_be_read_is_never_taken_for_off(world, damage):
    world.turn_on()
    world.vault().close()
    world.layout.state.write_text(damage)
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "record" and os.listdir(world.home) == []


def test_only_one_harbor_at_a_time(world):
    world.turn_on()
    with world.vault()._alone():
        with pytest.raises(V.VaultError) as error:
            world.launch()
    assert error.value.code == "busy"


def test_a_failed_self_test_closes_the_vault_and_stops_the_launch(world, monkeypatch):
    world.turn_on()
    world.vault().close()

    def broken(folder):
        raise OSError("no")
    monkeypatch.setattr(V, "_CHECKS", (("file locks", broken),))
    with pytest.raises(V.VaultError, match="failed a check: file locks") as error:
        world.launch()
    assert error.value.code == "self_test" and not world.mounted


def test_the_self_test_passes_on_an_ordinary_disk_and_leaves_nothing(world):
    before = snapshot(world.home)
    world.vault().self_test()
    assert snapshot(world.home) == before and not (world.home / V.SELF_TEST).exists()


# --- refusing to start ----------------------------------------------------------------------------------

def refused(world, words):
    """Turning on is refused with everything as it was."""
    before = snapshot(world.home)
    world.vault().request(on=True)
    world.vault().prepare(agreed="on")
    problem = world.vault().last_problem()
    assert problem and words in problem, problem
    assert world.record() is None and not world.layout.cipher.exists() and world.key() is None
    assert snapshot(world.home) == before and not world.mounted


def test_refuses_a_link_where_the_folder_should_be(world):
    elsewhere = world.user / "elsewhere"
    os.rename(world.home, elsewhere)
    os.symlink(elsewhere, world.home)
    before = snapshot(elsewhere)
    world.vault().request(on=True)
    world.launch()
    assert "may be a link" in world.vault().last_problem()
    assert world.home.is_symlink() and snapshot(elsewhere) == before and world.record() is None


def test_refuses_planted_folders_and_links_in_its_way(world):
    target = world.user / "target"
    target.mkdir()
    (target / "keep").write_text("keep")
    for path in (world.layout.staging, world.layout.returning):
        os.symlink(target, path)
        refused(world, "earlier attempt")
        path.unlink()
    world.layout.support.mkdir(parents=True, exist_ok=True)
    os.symlink(target, world.layout.cipher)
    world.vault().request(on=True)
    world.launch()
    assert world.record() is None and not world.vault().status()["can_turn_on"]
    assert (target / "keep").read_text() == "keep" and os.listdir(target) == ["keep"]


def test_a_cipher_folder_swapped_for_a_link_is_not_opened(world):
    world.turn_on()
    world.vault().close()
    moved = world.user / "moved"
    os.rename(world.layout.cipher, moved)
    os.symlink(moved, world.layout.cipher)
    with pytest.raises(V.VaultError, match="aren't at"):
        world.launch()


@pytest.mark.parametrize("name", ("engine", "logs"))
def test_refuses_a_link_harbor_would_write_through(world, name):
    os.rename(world.home / name, world.user / "outside")
    os.symlink(world.user / "outside", world.home / name)
    refused(world, f"~/.moe/{name} is a link")


def test_refuses_a_pipe_by_name(world):
    os.mkfifo(world.home / "pipe")
    world.vault().request(on=True)
    world.launch()
    assert "~/.moe/pipe is a pipe, socket or device" in world.vault().last_problem() and world.record() is None


def test_clears_the_sockets_a_killed_process_left(world, monkeypatch):
    (world.home / "run").mkdir()
    monkeypatch.chdir(world.home / "run")       # socket paths are short
    with socket.socket(socket.AF_UNIX) as stale:
        try:
            stale.bind("s")
        except PermissionError:
            pytest.skip("this sandbox allows no sockets")
    world.turn_on()
    assert not (world.home / "run" / "s").exists()


def test_refuses_when_something_uses_the_folder_or_the_disk_is_full(world):
    world.in_use = "“editor”"
    refused(world, "“editor” is using ~/.moe")
    world.in_use, world.files.space = None, 1000
    refused(world, "enough free disk space")


def test_refuses_to_merge_models(world):
    (world.layout.engine / "models").mkdir(parents=True)
    (world.layout.engine / "models" / "other").write_text("x")
    refused(world, "already holds models")


@pytest.mark.parametrize("step,status", (("-init", 7), ("-passwd", 24), ("mount", 19)))
def test_a_gocryptfs_failure_puts_everything_back(world, step, status):
    world.programs.fail = {step: status}
    refused(world, f"ended with {status}")


def test_refuses_a_format_the_recovery_key_could_not_open_alone(world):
    world.programs.flags = ["HKDF", "XChaCha20Poly1305", "DirIV", "EMENames", "LongNames", "Raw64"]
    refused(world, "a form Harbor doesn't know")


def test_a_copy_that_does_not_match_puts_everything_back(world, monkeypatch):
    real = V.Files.copy_file

    def flipped(self, source, target):
        real(self, source, target)
        if source.name == "notes.db":
            target.write_bytes(target.read_bytes()[:-1] + b"!")
    monkeypatch.setattr(V.Files, "copy_file", flipped)
    refused(world, "memory/notes.db didn't match")


# --- refusing to turn off -----------------------------------------------------------------------------------

def stays_on(world, words, before):
    problem = world.vault().last_problem()
    assert problem and words in problem, problem
    assert world.record()["state"] == "active" and world.vault().is_unlocked() and world.key()
    assert snapshot(world.home) == before


def test_a_turn_off_whose_copy_does_not_match_keeps_the_vault(world, monkeypatch):
    world.turn_on()
    before, real = snapshot(world.home), V.Files.copy_file

    def shortened(self, source, target):
        real(self, source, target)
        if source.name == "notes.db":
            os.truncate(target, 10)
    monkeypatch.setattr(V.Files, "copy_file", shortened)
    world.turn_off()
    stays_on(world, "memory/notes.db didn't match", before)
    assert not world.layout.returning.exists()


def test_a_turn_off_that_cannot_close_the_vault_keeps_it_and_its_models(world):
    world.turn_on()
    before = snapshot(world.home)
    world.programs.busy = 10
    world.turn_off()
    stays_on(world, "couldn't close its vault", before)
    assert (world.layout.engine / "models/one/weights.bin").read_bytes() == MODEL
    assert not world.layout.returning.exists()


def test_what_is_written_during_a_turn_off_is_not_lost(world, monkeypatch):
    world.turn_on()
    real = V.Vault._sync_tree

    def meanwhile(self, root):
        if root == world.layout.returning:
            (world.home / "late").write_text("late")
        real(self, root)
    monkeypatch.setattr(V.Vault, "_sync_tree", meanwhile)
    world.turn_off()
    assert world.record()["state"] == "active" and (world.home / "late").read_text() == "late"


def test_a_vault_that_closes_during_a_turn_off_is_not_taken_for_an_empty_one(world, monkeypatch):
    world.turn_on()
    before, real = snapshot(world.home), V.Vault._copy

    def closed(self, source, target, skip):
        world.unmount()
        real(self, source, target, skip)
    monkeypatch.setattr(V.Vault, "_copy", closed)
    world.turn_off()
    stays_on(world, "closed while its data was being copied out", before)


def test_turning_off_needs_the_vault_open(world):
    world.turn_on()
    world.vault().close()
    with pytest.raises(V.VaultError, match="is locked"):
        world.vault()._turn_off()
    world.store.items.clear()
    world.vault().request(on=False)
    with pytest.raises(V.VaultError) as error:
        world.launch()
    assert error.value.code == "key_missing" and world.layout.cipher.exists()


def test_a_folder_put_where_the_plain_copy_goes_is_left_alone(world):
    world.turn_on()
    before = snapshot(world.home)
    world.layout.returning.mkdir()
    (world.layout.returning / "mine").write_text("mine")
    assert not world.vault().status()["can_turn_off"]
    world.turn_off()
    stays_on(world, "still at", before)
    assert (world.layout.returning / "mine").read_text() == "mine"


# --- is it possible here ------------------------------------------------------------------------------------------

def test_availability_says_what_is_missing(world, tmp_path):
    fuse = tmp_path / "fuse"
    fuse.touch()
    store, programs = Store(Counter()), world.programs

    def ask(**changed):
        return V.availability(**{"runner": programs, "store": store, "user_home": world.user, "environ": {},
                                 "fuse": fuse, "mountinfo": world.mountinfo, **changed})
    assert ask() == (True, "The vault can be used here.")
    answers = [ask(environ={"HARBOR_HOME": "/x"}), ask(fuse=tmp_path / "none")]
    for name in ("gocryptfs", "fusermount3"):
        programs.missing = {name}
        answers.append(ask())
    programs.missing, programs.version = set(), "v1.8.0"
    answers.append(ask())
    programs.version = "v2.4.0"
    for state in ("locked", "setup", "unavailable"):
        store.status = lambda fresh=False, state=state: {"state": state}
        answers.append(ask())
    for word, (possible, why) in zip(("HARBOR_HOME", "/dev/fuse", "gocryptfs", "fuse3", "older", "locked", "set up",
                                      "set up"), answers, strict=True):
        assert not possible and word in why and why.endswith(".") and why.count(". ") == 0, why
    store.status = lambda fresh=False: {"state": "ready"}
    world.mountinfo.write_text(f"30 1 0:9 / {escape(os.path.realpath(world.user))} rw - btrfs /dev/mapper/home-sam rw\n")
    possible, why = ask()
    assert possible and "already encrypted" in why


def test_no_sentence_mentions_the_mac():
    text = Path(V.__file__).read_text()
    sentences = [v for v in vars(V).values() if isinstance(v, str) and " " in v and v is not V.__doc__]
    assert len(sentences) > 10
    for word in ("Keychain", "System Settings", "notch", "macOS", "this Mac"):
        assert word not in text


def test_finds_a_program_using_the_folder(tmp_path):
    folder, proc = tmp_path / "data", tmp_path / "proc"
    folder.mkdir()

    def process(number, name, *, uid=os.getuid(), cwd="/", files=(), command=""):
        (proc / str(number) / "fd").mkdir(parents=True)
        (proc / str(number) / "status").write_text(f"Name:\t{name}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (proc / str(number) / "comm").write_text(name + "\n")
        (proc / str(number) / "cmdline").write_text(command)
        os.symlink(cwd, proc / str(number) / "cwd")
        for n, target in enumerate(files):
            os.symlink(target, proc / str(number) / "fd" / str(n))
    inside = os.path.realpath(folder)
    process(10, "other", files=(inside + "-not/file", "/dev/null", "socket:[1]"))
    process(11, "root", uid=os.getuid() + 1, cwd=inside)
    process(os.getpid(), "us", cwd=inside)
    assert V.open_users(folder, proc) is None
    process(12, "editor", files=("/dev/null", inside + "/notes.db"))
    assert V.open_users(folder, proc) == "“editor”"
    assert V.open_users(folder, tmp_path / "no-proc") is None


def test_waits_for_a_mount_a_killed_launch_had_started(world, tmp_path):
    proc = tmp_path / "proc"
    (proc / "77").mkdir(parents=True)
    cipher = world.layout.cipher
    (proc / "77" / "cmdline").write_bytes(f"/usr/bin/gocryptfs\0-q\0--\0{cipher}\0{world.home}\0".encode())
    assert V.still_running(cipher, proc) and not V.still_running(cipher.parent, proc)
    world.turn_on()
    inside = snapshot(world.home)
    world.vault().close()
    vault, waits = world.vault(), []
    vault.running = lambda _: True

    def wait(_):
        waits.append(1)
        if len(waits) == 3:
            world.mount(cipher, next(cipher.glob("store-*")).name, read_only=False)
    vault.sleep = wait
    vault.prepare()
    assert len(waits) == 3 and snapshot(world.home) == inside
    vault.close()
    with pytest.raises(V.VaultError) as error:
        vault.prepare()
    assert error.value.code == "busy" and not world.mounted


# --- where the record is ------------------------------------------------------------------------------------------------

def test_the_record_is_found_whatever_the_data_folder_variable_says(tmp_path, monkeypatch):
    """A vault turned on from a terminal with XDG_DATA_HOME must not look off from the desktop,
    which doesn't have it, nor the other way round."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    settings = (None, str(tmp_path / "data"), "relative")
    for first in settings:
        for second in settings:
            for value in (first, second):
                monkeypatch.delenv("XDG_DATA_HOME", raising=False)
                if value:
                    monkeypatch.setenv("XDG_DATA_HOME", value)
                if value is first and shared.read_state() is None:
                    vault = V.Vault(V.Layout.standard(), V.Keys(Store(Counter())), files=V.Files())
                    vault._write({"schema_version": 1, "state": "active", "mountpoint": str(tmp_path / ".moe")})
            assert shared.read_state()["state"] == "active" and shared.locked_reason()
            assert V.Layout.standard().state == shared.state_path()
            vault._forget_record()
    folder = tmp_path / ".local/share/harbor/vault"
    assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700


def test_the_mac_still_looks_where_it_did(tmp_path, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert shared.support_dir(tmp_path).is_relative_to(tmp_path / "Library")


# --- the command ---------------------------------------------------------------------------------------------------------------

@pytest.fixture
def command(world, monkeypatch, capfd):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(V.Vault, "standard", classmethod(lambda cls, *, prompt=False: world.vault()))

    def run(*arguments, typed=""):
        monkeypatch.setattr(sys, "stdin", io.StringIO(typed))
        capfd.readouterr()
        status = V.main(list(arguments))
        out, err = capfd.readouterr()
        return status, (json.loads(out) if out else None), err
    return run


def test_the_command_runs_the_whole_life_of_a_vault(world, command):
    world.vault().request(on=True)                      # the window's route
    status, said, _ = command("mount")
    assert status == 0 and said["state"] == "off" and said["pending"] == "on"      # waits for the yes
    status, said, _ = command("mount", "--agreed-on")
    assert status == 0 and said["open"] and said["pending"] is None
    key, shown = world.key(), world.vault().recovery_key()
    assert command("unmount")[0] == 0 and not world.mounted
    world.store.items.clear()
    status, said, _ = command("mount")
    assert status == shared.LOCKED_EXIT and said["code"] == "key_missing" and said["recovery"] is True
    status, said, err = command("recover", typed="f" * 64 + "\n")
    assert status == shared.LOCKED_EXIT and said["code"] == "wrong_key" and "f" * 16 not in json.dumps(said) + err
    assert command("recover", typed=shown + "\n")[0] == 0 and world.key() == key
    world.vault().request(on=False)
    assert command("mount")[1]["state"] == "active"
    assert command("mount", "--agreed-off")[1]["state"] == "off"


def _locked_file(world, monkeypatch):
    """Harbor's own password file, before its passphrase."""
    state = {"backend": "file", "state": "locked"}
    monkeypatch.setattr(world.store, "status", lambda fresh=False: dict(state))
    world.store.broken = {"get", "set", "delete"}

    def unlock(passphrase):
        assert passphrase == "an invented passphrase"
        state["state"], world.store.broken = "ready", set()
    monkeypatch.setattr(world.store, "unlock", unlock, raising=False)
    return state


def test_the_command_says_when_it_needs_the_passphrase(world, command, monkeypatch):
    world.turn_on()
    command("unmount")
    state = _locked_file(world, monkeypatch)
    status, said, _ = command("mount")
    assert status == shared.LOCKED_EXIT and said["needs"] == "passphrase" and said["recovery"] is True
    state["backend"] = "keyring"
    assert command("mount")[1]["needs"] == "keyring"
    state["backend"] = "file"
    status, said, _ = command("mount", "--passphrase", typed="an invented passphrase\n")
    assert status == 0 and said["open"] and "needs" not in said


def test_a_requested_turn_on_waits_for_the_passphrase(world, command, monkeypatch):
    before = snapshot(world.home)
    _locked_file(world, monkeypatch)
    world.vault().request(on=True)
    for _ in range(2):                                  # Harbor starts without it, however often
        status, said, _ = command("mount", "--agreed-on")
        assert (status, said["state"], said["needs"], said["problem"]) == (0, "off", "passphrase", None)
        assert snapshot(world.home) == before
    status, said, _ = command("mount", "--agreed-on", "--passphrase", typed="an invented passphrase\n")
    assert status == 0 and said["state"] == "active" and said["open"] and "needs" not in said


def test_progress_comes_before_the_answer_and_names_no_file(world, command, monkeypatch, capfd):
    monkeypatch.setattr(V, "PROGRESS_S", 0)
    world.vault().request(on=True)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    assert V.main(["mount", "--progress", "--agreed-on"]) == 0
    *steps, last = [json.loads(line) for line in capfd.readouterr().out.splitlines()]
    assert last["ok"] and last["state"] == "active"
    assert {"copying", "saving", "checking"} <= {line["step"] for line in steps}
    assert all(set(line) == {"step", "done", "total"} and 0 <= line["done"] <= line["total"] for line in steps)


def test_a_launcher_that_is_gone_does_not_stop_the_work(world, command, monkeypatch):
    world.vault().request(on=True)

    class Gone(io.StringIO):
        def write(self, text):
            raise BrokenPipeError
    monkeypatch.setattr(V, "PROGRESS_S", 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", Gone())
        assert V.main(["mount", "--progress", "--agreed-on"]) == 0
    assert world.record()["state"] == "active" and world.mounted


def test_a_second_request_takes_the_first_one_back(world):
    vault = world.vault()
    vault.request(on=True)
    assert vault.status()["pending"] == "on"
    vault.request(on=False)
    assert vault.status()["pending"] is None and not V.present(world.layout.turn_off)
    world.turn_on()
    vault.request(on=True)                              # already on: nothing to do
    assert vault.status()["pending"] is None
    vault.request(on=False)
    assert vault.status()["pending"] == "off"
    vault.request(on=True)
    assert vault.status()["pending"] is None
    world.launch()
    assert world.record()["state"] == "active"


def test_the_status_says_where_the_models_are_even_when_locked(world):
    inside, outside = world.home / V.MODELS, world.layout.engine / "models"
    assert world.vault().status()["models"] == str(inside)
    world.turn_on()
    assert world.vault().status()["models"] == str(outside) and (outside / "one" / "weights.bin").is_file()
    world.vault().close()
    said = world.vault().status()
    assert (said["state"], said["open"], said["models"]) == ("active", False, str(outside))
    world.launch()
    world.turn_off()
    assert world.vault().status()["models"] == str(inside) and (inside / "one" / "weights.bin").is_file()


def test_a_second_launch_waits_a_little_for_the_first(world):
    vault, waits = world.vault(), []
    with world.vault()._alone():
        vault.sleep = waits.append
        with pytest.raises(V.VaultError, match="still opening or closing") as caught:
            with vault._alone():
                pass
    assert caught.value.code == "busy" and not caught.value.recovery_helps
    assert 3 <= sum(waits) <= 10
    with vault._alone():
        pass


@pytest.fixture
def card(world, monkeypatch):
    """The routes, called by the card itself."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from service import harbor_reset
    from service.linux.features import security
    monkeypatch.setattr(V.Vault, "standard", classmethod(lambda cls, *, prompt=False: world.vault()))
    monkeypatch.setattr(V, "availability", lambda: (True, "The vault can be turned on."))
    monkeypatch.setattr(harbor_reset, "caller_is_shell", lambda request: True, raising=False)
    monkeypatch.setenv(security.VAULT_STEP, "1")
    app = FastAPI()
    for router in security.routers():
        app.include_router(router)
    return TestClient(app)


def test_the_routes_ask_for_a_vault_and_take_it_back(world, card):
    first = card.get("/linux/vault").json()
    assert first == {"available": True, "detail": "The vault can be turned on.", "state": "off", "open": False,
                     "problem": None, "pending": None, "can_turn_on": True, "can_turn_off": False}
    assert card.post("/linux/vault", json={"on": False}).status_code == 409
    assert card.post("/linux/vault", json={"on": "yes"}).status_code == 400
    assert card.post("/linux/vault/recovery_key", json={}).status_code == 409
    assert card.post("/linux/vault", json={"on": True}).json()["pending"] == "on"
    assert card.post("/linux/vault", json={"on": False}).json() == first
    world.turn_on()
    shown = card.post("/linux/vault/recovery_key", json={})
    assert V.parse_recovery(shown.json()["recovery_key"]) == world.key()
    assert shown.headers["cache-control"] == "no-store"
    assert card.post("/linux/vault", json={"on": False}).json()["pending"] == "off"
    assert world.key() not in card.get("/linux/vault").text


def test_without_a_launcher_that_opens_it_no_vault_is_offered(world, card, monkeypatch):
    from service.linux.features import security
    monkeypatch.delenv(security.VAULT_STEP)
    said = card.get("/linux/vault").json()
    assert said["available"] is False and said["detail"] == security._NO_VAULT_STEP
    refused = card.post("/linux/vault", json={"on": True})
    assert refused.status_code == 409 and refused.json()["detail"] == security._NO_VAULT_STEP
    assert not V.present(world.layout.turn_on)


@pytest.mark.parametrize("proof", [False, None, 1, RuntimeError("invented"), "missing"])
def test_only_the_card_gets_the_recovery_key_or_changes_the_vault(world, card, monkeypatch, proof):
    from service import harbor_reset
    world.turn_on()

    def answer(request):
        if isinstance(proof, Exception):
            raise proof
        return proof
    if proof == "missing":
        monkeypatch.delattr(harbor_reset, "caller_is_shell")
    else:
        monkeypatch.setattr(harbor_reset, "caller_is_shell", answer)
    for path, body in (("/linux/vault/recovery_key", {}), ("/linux/vault", {"on": False})):
        refused = card.post(path, json=body)
        assert refused.status_code == 403 and "recovery_key" not in refused.text
    assert not V.present(world.layout.turn_off)


def test_a_page_in_a_browser_is_never_the_card(world, card):
    world.turn_on()
    assert card.post("/linux/vault/recovery_key", json={}, headers={"Origin": "http://localhost"}).status_code == 403


def test_the_command_refuses_what_it_does_not_know(world, command):
    for arguments in ((), ("open",), ("mount", "--force"), ("recovery-key",), ("status", "--prompt")):
        assert command(*arguments)[0] == 64


@pytest.mark.parametrize("record, status", [
    ({"state": "active"}, shared.LOCKED_EXIT), ({"state": "migrating"}, shared.LOCKED_EXIT),
    ({"state": "disabling"}, shared.TURNING_OFF_EXIT), ("not a record", shared.LOCKED_EXIT)])
def test_the_service_itself_refuses_to_start_without_its_vault(tmp_path, record, status):
    """The real service.main in its own process, as Linux, whatever the launcher did or forgot."""
    home = tmp_path / "user"
    folder = home / ".local" / "share" / "harbor" / "vault"
    folder.mkdir(parents=True, mode=0o700)
    if isinstance(record, dict):
        record = json.dumps({"schema_version": shared.SCHEMA_VERSION, "mountpoint": str(home / ".moe"), **record})
    (folder / "vault.json").write_text(record)
    code = ("from service import hostplatform as h; h.IS_LINUX, h.IS_MACOS = True, False\n"
            "import service.main")
    env = {**{k: v for k, v in os.environ.items() if k != "HARBOR_HOME"}, "HOME": str(home)}
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == status and "not starting" in done.stderr, done.stderr[-500:]
    assert not (home / ".moe").exists()


def test_importing_it_loads_nothing_heavy():
    code = ("import sys; import service.linux.vault; "
            "print([m for m in ('fastapi', 'httpx', 'sqlite3', 'service.linux.secrets', 'service.main') if m in sys.modules])")
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert done.stdout.strip() == "[]", done.stderr


def test_a_reset_keeps_the_key_this_vault_uses(monkeypatch, tmp_path):
    """secrets.erase_all must know the vault's own key and place, or a reset would lock
    Harbor out of its folder."""
    from service.linux import secrets
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    assert secrets.VAULT_SERVICE == V.SERVICE
    assert not secrets._vault_here()
    V.Layout.standard(tmp_path).cipher.mkdir(parents=True)
    assert secrets._vault_here()


# --- a request waits for the person's yes in Harbor's window -------------------------------------------

def test_a_request_is_carried_out_only_with_the_person_s_yes_for_it(world):
    before = snapshot(world.home)
    vault = world.vault()
    vault.request(on=True)
    for agreed in (None, "off", "yes", True):
        vault.prepare(agreed=agreed)
        assert world.record() is None and snapshot(world.home) == before and vault.status()["pending"] == "on"
    vault.prepare(agreed="on")
    assert world.record()["state"] == "active" and vault.status()["pending"] is None
    inside = snapshot(world.home)
    vault.request(on=False)
    for agreed in (None, "on"):
        vault.prepare(agreed=agreed)
        assert world.record()["state"] == "active" and snapshot(world.home) == inside
    vault.prepare(agreed="off")
    assert world.record() is None


def test_a_no_in_the_window_takes_the_request_back(world, command):
    world.vault().request(on=True)
    assert command("decline")[:2] == (0, {"ok": True, **world.vault().status()})
    assert world.vault().status()["pending"] is None
    assert command("mount", "--agreed-on")[1]["state"] == "off"


@pytest.mark.parametrize("words", [["turn-on"], ["turn-off"], ["mount", "--agreed-on", "--agreed-off"],
                                   ["unmount", "--agreed-off"]])
def test_nothing_outside_the_window_can_turn_it_on_or_off(world, command, words):
    status, said, err = command(*words)
    assert status == 64 and said is None and "usage" in err
    assert not world.layout.turn_on.exists() and not world.layout.turn_off.exists()



def test_a_disk_the_turn_on_filled_is_freed_and_the_next_launch_goes_on(world, monkeypatch):
    """No room to save anything while the half-made vault exists: it goes first, then the record."""
    before = snapshot(world.home)

    def full(name):
        real = getattr(V.Files, name)

        def act(files, *args, **options):
            if world.layout.cipher.exists() and any(world.layout.cipher.iterdir()) and world.record() \
                    and world.record().get("step") in ("mounted", "staged", "undoing", "copied"):
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(files, *args, **options)
        return act
    for name in ("write_new", "copy_file"):
        monkeypatch.setattr(CountingFiles, name, full(name))
    world.vault().request(on=True)
    world.launch()
    problem = world.vault().last_problem()
    assert world.record() is None and not world.layout.cipher.exists() and not world.layout.doomed.exists()
    assert snapshot(world.home) == before and not world.mounted
    assert "filled up" in problem and str(world.layout.cipher) in problem, problem
    world.launch()                                          # and nothing waits at the next one
    assert world.record() is None


def test_a_full_disk_that_stops_an_undoing_says_which_folder_holds_the_space(world, monkeypatch):
    world.vault().request(on=True)
    monkeypatch.setattr(V.Vault, "_roll_back", lambda self: (_ for _ in ()).throw(OSError(errno.ENOSPC, "full")))
    world.programs.fail = {"mount": 19}                 # the turn-on stops with its vault made
    with pytest.raises(V.VaultError) as raised:
        world.launch()
    assert str(world.layout.cipher) in str(raised.value) and "disk is full" in str(raised.value)



def test_the_command_keeps_the_key_out_of_core_files_and_other_processes(world, command, monkeypatch):
    import ctypes
    import resource
    asked = []
    monkeypatch.setattr(resource, "setrlimit", lambda which, limits: asked.append(("core", which, limits)))

    class Libc:
        def __init__(self, *a, **k):
            pass

        def prctl(self, *words):
            asked.append(("prctl", *words))
            return 0
    monkeypatch.setattr(ctypes, "CDLL", Libc)
    assert command("status")[0] == 0
    assert asked == [("core", resource.RLIMIT_CORE, (0, 0)), ("prctl", V.PR_SET_DUMPABLE, 0, 0, 0, 0)]
    assert V.PR_SET_DUMPABLE == 4


def test_what_cannot_be_kept_out_is_said_and_stops_nothing(world, command, monkeypatch):
    import resource
    monkeypatch.setattr(resource, "setrlimit", lambda *a: (_ for _ in ()).throw(ValueError("not allowed")))
    status, said, err = command("status")
    assert status == 0 and said["ok"] and "core files" in err

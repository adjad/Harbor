#!/usr/bin/env python3
"""Check service/linux/vault.py with the real gocryptfs and FUSE. CI runs it on Ubuntu 24.04:

    python linux/jail/vault_live_check.py --root EMPTY_FOLDER [--keyring]

Everything is invented and stays in that folder, which must be empty and not your home. The
key lives in this process's memory. With --keyring (on a test bus, as in linux-security.yml)
it also runs `python -m service.linux.vault` against the real password store.

Crashes are real ones: a child process that leaves without cleaning up, or is killed, while
gocryptfs goes on running, or is killed too, as a restart would. What it can't do is cut the
power, so it says nothing about what a disk still had in its own memory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import random
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from service import vault as shared  # noqa: E402
from service.linux import vault as V  # noqa: E402

failures = 0


def check(name: str, passed: bool, detail: object = "") -> None:
    global failures
    failures += not passed
    print(("ok   " if passed else "FAIL ") + name + ("" if passed or not detail else f"   [{detail}]"), flush=True)


class Store:
    """service.linux.secrets, in memory. A child process reports its changes through a pipe, so
    that they outlive it as the real store's would."""

    class SecretsError(Exception):
        pass

    def __init__(self):
        self.items, self.pipe = {}, None

    def get(self, service, account):
        return self.items.get((service, account))

    def set(self, service, account, value, label=""):
        self.items[service, account] = value
        self._tell([service, account, value])

    def delete(self, service, account):
        self.items.pop((service, account), None)
        self._tell([service, account, None])

    def _tell(self, change):
        if self.pipe is not None:
            os.write(self.pipe, json.dumps(change).encode() + b"\n")

    def hear(self, read: int) -> None:
        with os.fdopen(read, "rb") as changes:
            for line in changes:
                service, account, value = json.loads(line)
                if value is None:
                    self.items.pop((service, account), None)
                else:
                    self.items[service, account] = value


class StoppingFiles(V.Files):
    """Leaves the process, with nothing closed or undone, at the chosen change to the disk."""
    stop_at, done = 0, 0


def _stopping(name):
    def method(self, *args, **options):
        self.done += 1
        if self.done == self.stop_at:
            os._exit(9)
        return getattr(V.Files, name)(self, *args, **options)
    return method


for _name in ("mkdir", "rename", "unlink", "rmdir", "write_new", "symlink", "copy_file", "set_details", "fsync"):
    setattr(StoppingFiles, _name, _stopping(_name))


class Person:
    """One invented person with a ~/.moe of their own."""

    def __init__(self, root: Path, name: str, *, small: bool = False):
        self.user = root / name
        support = self.user / ".local/share/harbor/vault"
        self.layout = V.Layout(self.user / ".moe", support)
        self.home, self.store = self.layout.home, Store()
        self.home.mkdir(parents=True)
        os.chmod(self.home, 0o700)
        self._fill(small)
        self.before = self.look()

    def _fill(self, small: bool) -> None:
        rng = random.Random(7)
        sizes = (0, 1, 4095, 4096, 4097, 131072, 3_000_001)[:4 if small else None]
        for size in sizes:
            self._put(f"memory/size {size}", rng.randbytes(size))
        for n in range(0 if small else 150):
            self._put(f"many/{n % 7}/note-{n}.txt", f"invented note {n}".encode())
        self._put("logs/" + "long" * 60, b"a name of 240 letters")
        self._put("café 日本.txt", b"accents")
        self._put(V.MODELS + "/one/weights.bin", rng.randbytes(50_000))
        os.symlink("café 日本.txt", self.home / "link")
        os.symlink("/nowhere/at all", self.home / "dangling")
        database = sqlite3.connect(self.home / "memory" / "notes.db")
        database.execute("CREATE TABLE notes (body TEXT)")
        database.execute("INSERT INTO notes VALUES ('invented')")
        database.commit()
        database.close()
        self._put("locked/key.pem", b"invented")
        os.chmod(self.home / "locked/key.pem", 0o400)
        os.utime(self.home / "locked/key.pem", (1_700_000_000, 1_700_000_000))
        os.chmod(self.home / "locked", 0o500)

    def _put(self, name: str, data: bytes) -> None:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def look(self) -> dict:
        """Everything but the models, which stay outside the vault: modes, times, content."""
        found = {}
        for path, info in V.list_tree(self.home, V.HOUSEKEEPING | {"engine"}).items():
            full = self.home / path
            if stat.S_ISLNK(info.st_mode):
                what = os.readlink(full)
            else:
                what = hashlib.sha256(full.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else ""
            found[path] = (info.st_mode, info.st_mtime_ns if path.startswith("locked/") else 0, what)
        return found

    def models(self, vault_on: bool) -> bool:
        place = self.layout.engine / "models" if vault_on else self.home / V.MODELS
        return (place / "one/weights.bin").is_file() and (place / "one/weights.bin").stat().st_size == 50_000

    def vault(self, files: V.Files | None = None) -> V.Vault:
        return V.Vault(self.layout, V.Keys(self.store), files=files or V.Files(), applies=lambda: True)

    def ask(self, *, on: bool) -> str | None:
        """Asked in the window, and agreed to there at the next launch."""
        self.vault().request(on=on)
        self.vault().prepare(agreed="on" if on else "off")
        return self.vault().last_problem()

    def refused(self, typed: str | None = None) -> str:
        """The code a launch is refused with, or "" when it isn't."""
        try:
            self.vault().prepare(typed)
        except V.VaultError as error:
            return error.code
        return ""

    def record(self) -> dict | None:
        return self.vault().read()

    def settled(self) -> bool:
        record, mounted = self.record(), self.vault().mounted()
        tidy = not V.present(self.layout.staging) and not V.present(self.layout.returning)
        if record:
            good = record["state"] == "active" and "step" not in record and self.vault().is_unlocked()
        else:
            good = mounted == "none" and not V.present(self.layout.cipher) and not self.store.items
        return good and tidy and self.look() == self.before and self.models(bool(record))

    def daemon(self) -> list[int]:
        """The gocryptfs processes of this vault, which are this check's own."""
        found = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit():
                try:
                    words = (entry / "cmdline").read_bytes().split(b"\0")
                except OSError:
                    continue
                if words[0].endswith(b"gocryptfs") and os.fsencode(self.layout.cipher) in words:
                    found.append(int(entry.name))
        return found

    def kill_daemon(self) -> None:
        for number in self.daemon():
            os.kill(number, signal.SIGKILL)
        for _ in range(100):
            if not self.daemon():
                return
            time.sleep(0.05)

    def in_a_child(self, *, step: str = "", action: int = 0, seconds: float = 0) -> bool:
        """Launch in another process, and end it there: at a recorded step, at the nth change to
        the disk, or with a kill after so many seconds. False when it finished first."""
        read, write = os.pipe()
        child = os.fork()
        if child == 0:
            status = 1
            try:
                os.close(read)
                self.store.pipe = write
                files = StoppingFiles()
                files.stop_at = action
                vault = self.vault(files)
                real = vault._record

                def record(entry, name):
                    real(entry, name)
                    if name == step:
                        os._exit(9)
                vault._record = record
                vault.prepare(agreed=vault.status()["pending"])     # the person said yes in the window
                status = 0
            finally:
                os._exit(status)
        os.close(write)
        if seconds:
            time.sleep(seconds)
            os.kill(child, signal.SIGKILL)
        _, ended = os.waitpid(child, 0)
        self.store.hear(read)
        code = os.waitstatus_to_exitcode(ended)
        if code not in (0, 9, -signal.SIGKILL):
            check("the child process did its part", False, code)
        return code != 0

    def clear(self) -> None:
        if self.vault().mounted() in ("vault", "dead"):
            self.vault()._unmount()


def spellings(key: str) -> list[bytes]:
    return [key.encode(), key.upper().encode(), V.recovery_form(key).encode(), bytes.fromhex(key)]


def holds_key(data: bytes, key: str) -> bool:
    return any(text in data for text in spellings(key))


def key_on_disk(root: Path, key: str) -> list[str]:
    found = []
    for folder, _, names in os.walk(root):
        for name in names:
            path = os.path.join(folder, name)
            if os.path.isfile(path) and not os.path.islink(path):
                with open(path, "rb") as source:
                    if holds_key(source.read(), key):
                        found.append(path)
    return found


def gocryptfs(*words: str, typed: str) -> int:
    """Without Harbor's code: what a person could type."""
    return subprocess.run(["gocryptfs", "-q", "-nosyslog", *words], input=typed, text=True, timeout=60,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def ordinary_life(root: Path) -> None:
    one = Person(root, "first person")
    note = one.ask(on=True)
    check("the vault turns on", (one.record() or {}).get("state") == "active", note)
    if not one.record():
        return
    key = one.store.get(V.SERVICE, V.ACCOUNT)
    check("every file is in it, with its content, permissions and times", one.look() == one.before)
    check("the models stay outside", one.models(True) and not (one.home / V.MODELS).exists())
    check("no plain copy is left", not one.layout.staging.exists() and not one.layout.returning.exists())
    check("the folder is ours and 0700", os.lstat(one.home).st_uid == os.getuid()
          and stat.S_IMODE(os.lstat(one.home).st_mode) == 0o700)
    check("the service sees it open", shared.is_unlocked(shared.read_state(one.user), one.user))
    names = [name for _, folders, files in os.walk(one.layout.cipher) for name in folders + files]
    check("no file name is readable in the encrypted folder", names and not any("note" in n or "memory" in n for n in names))
    check("the spare copy of gocryptfs.conf is gone", not (one.layout.cipher / "gocryptfs.conf.bak").exists())

    daemons = one.daemon()
    seen = b"".join((Path("/proc") / str(n) / part).read_bytes() for n in daemons for part in ("cmdline", "environ"))
    check("the key is not in the running program's arguments or environment", len(daemons) == 1 and not holds_key(seen, key))
    try:
        one.vault().self_test()
        passed = True
    except V.VaultError as error:
        passed = str(error)
    check("the self-test passes", passed is True, passed)

    user = subprocess.Popen(["sleep", "300"], cwd=one.home)
    check("a vault in use is not closed by force", not one.vault().close() and one.vault().is_unlocked())
    check("and is not turned off", "sleep" in (one.ask(on=False) or "") and one.vault().is_unlocked())
    user.kill()
    user.wait()
    check("it closes when nothing uses it", one.vault().close() and os.listdir(one.home) == [])
    check("the key is in no file", not key_on_disk(root, key), key_on_disk(root, key))

    (one.home / V.MARKER).write_text("planted")
    check("a planted marker doesn't count as open", not shared.is_unlocked(shared.read_state(one.user), one.user)
          and one.refused() == "stray")
    (one.home / V.MARKER).unlink()
    check("it opens again at the next launch", not one.refused() and one.look() == one.before)

    # Looked up right before, so the kernel still remembers the folder and the marker.
    os.lstat(one.home / V.MARKER)
    one.kill_daemon()
    check("a dead vault is seen as dead", one.vault().mounted() == "dead", one.vault().mounted())
    check("and not as open, by the service or in settings",
          not shared.is_unlocked(shared.read_state(one.user), one.user) and shared.locked_reason(one.user) is not None
          and not one.vault().is_unlocked() and not one.vault().status()["open"])
    check("the next launch clears it and opens the vault", not one.refused() and one.look() == one.before)

    lost_keys(root, one, key)

    (one.home / "written in the vault").write_bytes(b"later")
    one.before = one.look()
    note = one.ask(on=False)
    check("the vault turns off", one.record() is None, note)
    check("everything is back, with the models, and the vault and its key are gone", one.settled())


def lost_keys(root: Path, one: Person, key: str) -> None:
    """The recovery key must open the files with everything else that could open them gone."""
    written_down, conf = one.vault().recovery_key(), one.layout.cipher / "gocryptfs.conf"
    one.vault().close()
    saved = conf.read_bytes()

    one.store.items.clear()
    check("without the saved key it stays closed", one.refused() == "key_missing" and one.vault().mounted() == "none")
    check("a wrong recovery key is refused", one.refused("0" * 64) == "wrong_key" and not one.store.items)
    check("the recovery key opens it", not one.refused(written_down) and one.look() == one.before)
    check("and is saved again", one.store.get(V.SERVICE, V.ACCOUNT) == key)

    # The password in gocryptfs.conf becomes one nobody knows: only the master key is left.
    one.vault().close()
    changed = gocryptfs("-passwd", "--", str(one.layout.cipher), typed=f"{key}\n{V.new_key()}\n")
    (conf.parent / "gocryptfs.conf.bak").unlink(missing_ok=True)
    elsewhere = root / "another mount point"
    elsewhere.mkdir()
    check("the normal password no longer opens it",
          changed == 0 and gocryptfs("--", str(one.layout.cipher), str(elsewhere), typed=key + "\n") == 12)
    one.store.items.clear()
    check("with the password lost, the recovery key opens it", not one.refused(written_down) and one.look() == one.before)

    one.vault().close()
    conf.unlink()
    one.store.items.clear()
    check("with gocryptfs.conf gone, a wrong key is refused", one.refused("0" * 64) == "wrong_key")
    check("and the recovery key opens it", not one.refused(written_down) and one.look() == one.before)
    (one.home / "memory" / "after recovery").write_text("written")
    one.vault().close()

    opened = gocryptfs("-masterkey=stdin", "-ro", "--", str(one.layout.cipher), str(elsewhere), typed=key + "\n")
    check("gocryptfs alone opens it with the recovery key, without Harbor",
          opened == 0 and (elsewhere / "memory" / "after recovery").read_text() == "written")
    subprocess.run(["fusermount3", "-u", str(elsewhere)], check=False)
    conf.write_bytes(saved)
    os.chmod(conf, 0o400)
    check("with gocryptfs.conf back, the saved key opens it as before", not one.refused())
    (one.home / "memory" / "after recovery").unlink()
    check("and what was written by way of the recovery key was all right", one.look() == one.before)


def refusals(root: Path) -> None:
    one = Person(root, "refused person", small=True)
    user = subprocess.Popen(["sleep", "300"], cwd=one.home)
    note = one.ask(on=True) or ""
    user.kill()
    user.wait()
    check("a folder in use is not moved, and the program is named", "sleep" in note and one.settled(), note)
    os.rename(one.home, one.user / "elsewhere")
    os.symlink(one.user / "elsewhere", one.home)
    note = one.ask(on=True) or ""
    check("a link at ~/.moe is refused", "link" in note and one.home.is_symlink() and one.record() is None, note)


def crashes(root: Path) -> None:
    on_steps = ("start", "key", "cipher", "moving", "staged", "mounted", "copied", "undoing")
    cuts = [(False, {"step": step}) for step in on_steps[:-1]] + [(True, {"step": s}) for s in ("copying-out", "detached")]
    cuts += [(on, {"action": n}) for on in (False, True) for n in range(5, 400, 11)]
    cuts += [(on, {"seconds": s / 10}) for on in (False, True) for s in range(1, 16, 2)]
    done, finished = 0, set()
    for number, (vault_on, cut) in enumerate(cuts):
        if (vault_on, "action") in finished and "action" in cut:
            continue        # the last one was past the end
        one = Person(root, f"crash {number}", small=True)
        what = f"turning {'off' if vault_on else 'on'}, cut short at {cut}"
        try:
            if vault_on:
                one.ask(on=True)
                assert one.settled(), "could not be turned on"
            one.vault().request(on=not vault_on)
            if not one.in_a_child(**cut) and "action" in cut:
                finished.add((vault_on, "action"))
            if number % 2:
                one.kill_daemon()       # as a restart of the computer would
            if number % 3 == 0:
                one.in_a_child(action=3 + number % 17)      # and again while it recovers
            one.vault().prepare(agreed=one.vault().status()["pending"])
            good = one.settled()
            detail = (one.record(), one.vault().last_problem())
        except (AssertionError, V.VaultError, OSError) as error:
            good, detail = False, repr(error)
        done += 1
        if not good or "step" in cut:
            check(what + " loses nothing", good, detail)
        one.clear()
    check(f"{done} interrupted turn-ons and turn-offs lost nothing (those above included)", done > 30)


def the_command(root: Path) -> None:
    """The launcher's way in, with the key in the real password store."""
    from service.linux import secrets
    one = Person(root, "keyring person", small=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_DATA", "HARBOR_"))} | {"HOME": str(one.user)}
    said = []

    def run(*words, typed=""):
        done = subprocess.run([sys.executable, "-m", "service.linux.vault", *words], cwd=REPO, env=env, input=typed,
                              capture_output=True, text=True, timeout=300)
        said.append(done.stdout + done.stderr)
        return done.returncode, json.loads(done.stdout or "{}")

    check("command: nothing outside the window turns it on or off",
          run("turn-on")[0] == 64 and run("turn-off")[0] == 64 and not one.layout.turn_on.exists())
    one.vault().request(on=True)                        # what the window's route does
    status, answer = run("mount")
    check("command: a request waits for the person's yes", status == 0 and answer.get("state") == "off"
          and answer.get("pending") == "on", said[-1])
    status, answer = run("mount", "--agreed-on")
    check("command: turns it on and opens it", status == 0 and answer.get("open") is True, said[-1])
    program = one.home / "engine" / "invented-program"
    program.parent.mkdir(exist_ok=True)
    shutil.copy("/usr/bin/env", program)
    ran = subprocess.run([program, "echo", "ran"], capture_output=True, text=True, timeout=30)
    check("command: a program starts from inside the vault", ran.stdout == "ran\n", ran.stderr)
    program.unlink()
    check("command: the models are where it says", Path(answer["models"]).is_dir() and answer["pending"] is None, said[-1])
    key = secrets.get(V.SERVICE, V.ACCOUNT)
    check("command: the key is in the password store", bool(key) and one.look() == one.before)
    check("command: closes it", run("unmount")[0] == 0 and os.listdir(one.home) == [])
    secrets.delete(V.SERVICE, V.ACCOUNT)
    status, answer = run("mount")
    check("command: a lost key stops the launch and offers recovery",
          status == shared.LOCKED_EXIT and answer.get("code") == "key_missing" and answer.get("recovery") is True, said[-1])
    check("command: the recovery key opens it and is saved again",
          run("recover", typed=V.recovery_form(key or "0" * 64) + "\n")[0] == 0
          and secrets.get(V.SERVICE, V.ACCOUNT) == key and one.look() == one.before, said[-1])
    one.vault().request(on=False)
    check("command: turns it off", run("mount", "--agreed-off")[1].get("state") == "off"
          and one.look() == one.before and secrets.get(V.SERVICE, V.ACCOUNT) is None, said[-1])
    check("command: nothing it said holds the key", bool(key) and not holds_key("".join(said).encode(), key))


# A document's reader in the sandbox, with Harbor's folder the open vault: its work folder is in
# the vault, it writes there, and it sees nothing else of Harbor's.
_READER = r"""
import asyncio, json, os, sys
from pathlib import Path
from service import documents, hostplatform
from service.linux import sandbox
from service.paths import MOE_DIR
form = sandbox.check()
if form is None:
    print(json.dumps({"form": None, "why": sandbox.reason()}))
    raise SystemExit
(Path(MOE_DIR) / "act_for_me.json").write_text("invented")
work = ("import os,json\nw=os.environ['TMPDIR']\nout={}\n"
        "def t(n,f):\n  try: f(); out[n]=True\n  except Exception: out[n]=False\n"
        "t('writes',lambda:open(w+'/page.png','w').write('x'))\n"
        "t('reads Harbor data',lambda:open(" + repr(str(Path(MOE_DIR) / "act_for_me.json")) + ").read())\n"
        "print(json.dumps({'out':out,'w':w}))")
with documents._private_folder() as folder:
    got = asyncio.run(documents.run_child(work, [], b"", timeout=60))
    inside = Path(folder).resolve().is_relative_to(Path(MOE_DIR).resolve())
(Path(MOE_DIR) / "act_for_me.json").unlink()
root = sandbox.work_root()
root.rmdir()                                # made for this check: the vault is compared after it
print(json.dumps({"form": form.name, "got": got, "inside": inside, "gone": not Path(folder).exists(),
                  "root": str(root)}))
"""


def reader_inside_the_vault(root: Path) -> None:
    """A person of its own: what the service's modules leave in ~/.moe must not upset the others."""
    one = Person(root, "reader person", small=True)
    problem = one.ask(on=True)
    if not one.vault().is_unlocked():
        check("a reader's vault opens", False, problem)
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_DATA", "HARBOR_"))} | {"HOME": str(one.user)}
    before = one.look()
    done = subprocess.run([sys.executable, "-c", _READER], cwd=REPO, env=env, capture_output=True, text=True,
                          timeout=300)
    try:
        said = json.loads(done.stdout.splitlines()[-1])
    except (IndexError, ValueError):
        check("a reader runs in the sandbox inside the vault", False, done.stderr[-600:])
        return
    if said.get("form") is None:
        print(f"skip a reader inside the vault: no sandbox here ({said.get('why')})")
        return
    out = said["got"]["out"]
    check(f"a reader ({said['form']}) works in the open vault and sees none of Harbor's data",
          out == {"writes": True, "reads Harbor data": False} and said["inside"] and said["gone"]
          and one.vault().is_unlocked() and Path(said["root"]).is_relative_to(one.home), said)
    after = one.look()
    print("     the service's modules added to ~/.moe: "
          + (", ".join(sorted(set(after) - set(before))) or "nothing"))
    one.clear()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--keyring", action="store_true")
    chosen = parser.parse_args()
    root, real = chosen.root.resolve(), Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    if not root.is_dir() or os.listdir(root) or root == real or root in real.parents or (real / ".moe") in (root, *root.parents):
        print("Give --root an empty folder that isn't your home or Harbor's.")
        return 2
    os.environ.pop("HARBOR_HOME", None)
    runner = V.Runner()
    program = runner.find("gocryptfs")
    print("     " + (runner.run([program, "-version"], want_output=True)[1].strip() if program else "no gocryptfs"))
    possible, why = V.availability(user_home=root, environ={}, ask_store=False)
    check("the vault is available here", possible, why)
    if not possible:
        return 1
    ordinary_life(root)
    refusals(root)
    crashes(root)
    reader_inside_the_vault(root)
    if chosen.keyring:
        the_command(root)
    print(f"{failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

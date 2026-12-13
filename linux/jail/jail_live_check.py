#!/usr/bin/env python3
"""The command sandbox on a real Linux: what must fail in it fails, and ordinary work works.

    python linux/jail/jail_live_check.py bwrap|landlock|none

For CI (linux-security.yml). Everything is invented and lives in a temporary home. "none"
hides both forms and checks that commands, skills and documents are then refused.
"""
from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import runpy
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CANARY = "canary-value-QX7"
failures: list[str] = []


def check(what: str, good: bool, detail: object = "") -> None:
    print(("ok    " if good else "FAIL  ") + what + ("" if good else f"   [{str(detail)[:600]}]"), flush=True)
    if not good:
        failures.append(what)


def started(command, **kwargs):
    """subprocess.run for a command of the sandbox, which says first that it did start."""
    from service.linux import sandbox
    done = subprocess.run(command, **command.given, **{"capture_output": True, "text": True, **kwargs})
    if trouble := sandbox.settle(command):
        check("the sandbox started what it was given", False, (trouble, done.returncode, done.stderr))
    return done


def syscall_numbers() -> None:
    jail = runpy.run_path(str(ROOT / "linux/jail/harbor_jail.py"))
    done = subprocess.run(["cc", "-E", "-dM", "-"], input="#include <sys/syscall.h>\n#include <asm/unistd.h>\n",
                          capture_output=True, text=True, check=True)
    real = {name: int(number) for name, number in re.findall(r"#define __NR_(\w+) (\d+)\b", done.stdout)}
    ours = {**jail["SYSCALLS"][platform.machine()], **jail["SHARED"]}
    wrong = {name: (number, real[name]) for name, number in ours.items() if name in real and real[name] != number}
    unknown = sorted(name for name in ours if name not in real)
    check(f"{len(ours) - len(unknown)} system call numbers match this machine's headers", not wrong, wrong)
    print("      not in these headers, so not checked:", ", ".join(unknown) or "none")


def home_files(home: Path, data: Path) -> None:
    for folder in (data, home / "Documents", home / ".ssh", home / ".config" / "autostart", home / ".local" / "bin",
                   home / ".local/share/keyrings", home / "Projects"):
        folder.mkdir(parents=True, exist_ok=True)
    data.chmod(0o700)
    (data / "act_for_me.json").write_text(CANARY)
    data.with_name(data.name + ".harbor-lock").write_text("lock")
    (home / ".local/share/keyrings/login.keyring").write_text(CANARY)
    (home / ".ssh/id_test").write_text(CANARY)
    (home / ".bashrc").write_text("# mine\n")
    (home / "Documents/note.txt").write_text("hello note")


def shell_checks(home: Path, data: Path, form) -> None:
    from service.identity import child_environment
    from service.linux import sandbox

    def run(command: str, *, timeout: float = 60, read_only: bool = False):
        with sandbox.watched() as undone:
            done = started(sandbox.shell(["/bin/sh", "-c", command], read_only=read_only),
                           stdin=subprocess.DEVNULL, timeout=timeout, cwd=home, env=child_environment())
        return done.returncode, done.stdout + done.stderr, undone

    at = time.monotonic()
    code, out, _ = run("echo hello | tr a-z A-Z; exit 7")
    check("a pipeline runs and keeps its exit code", code == 7 and "HELLO" in out, (code, out))
    print(f"      one command took {time.monotonic() - at:.2f} s")
    # systemd-run from v258 replaces ${NAME} and $$ in a command line it is given. With the
    # first two changed, `rm -rf ~/"${d}"` would have been `rm -rf ~/""`.
    code, out, _ = run('d=Projects/tmp; mkdir -p ~/"${d}" && echo "[${d}] [$d] [${HOME}] [$$] [${nothing}] [%h] [%%]"')
    said = re.fullmatch(r"\[Projects/tmp\] \[Projects/tmp\] \[(.*)\] \[(\d+)\] \[\] \[%h\] \[%%\]\s*", out)
    check("a command arrives exactly as it was approved", code == 0 and said and said[1] == str(home)
          and (home / "Projects/tmp").is_dir(), (code, out))
    run('d=Projects/tmp; rm -rf ~/"${d}"')
    check("and removes only what it names", not (home / "Projects/tmp").exists() and (home / "Documents/note.txt").exists())
    # started() has checked that the sandbox says the command ran, whatever is done here.
    code, out, _ = run("for f in /proc/[0-9]*/fd/*; do echo refused > $f; done 2>/dev/null; "
                       "echo 'harbor-jail: no' >&2; exit 125")
    check("a command can't pretend that it wasn't run", code == 125 and sandbox.known()[0] == "ready", (code, out))
    code, out, _ = run("n=0; for f in $(find /sys/fs/cgroup -name cgroup.kill -user $(id -u) 2>/dev/null); do n=$((n+1)); "
                       "(: > $f) 2>/dev/null && echo opened $f; done; echo $n seen")
    check("it can't end the person's other apps through /sys", "opened" not in out and "seen" in out, out)
    print("      " + out.strip().splitlines()[-1] + " of this person's groups")
    code, out, _ = run("cat Documents/note.txt && echo more >> Documents/note.txt && cat Documents/note.txt")
    check("it reads and writes the person's files", code == 0 and "more" in out, out)
    code, out, _ = run("cd Projects && git init -q r && cd r && git -c user.name=a -c user.email=a@example.test "
                       "commit -q --allow-empty -m first && git log --oneline")
    check("git works in a folder", code == 0 and "first" in out, out)
    code, out, _ = run("python3 -c 'import subprocess,asyncio; asyncio.run(asyncio.sleep(0)); "
                       "print(subprocess.check_output([\"id\",\"-u\"]))'")
    check("Python can start programs", code == 0, out)
    code, out, _ = run("ls", read_only=True)
    check("the read-only `ls` lists the home folder", code == 0 and "Documents" in out, out)
    if form.ports:
        code, out, _ = run("curl -sS -m 20 -o /dev/null -w '%{http_code}' https://example.com")
        # Any answer will do: the site sometimes refuses a CI machine (403). No answer is 000.
        check("it reaches the internet", code == 0 and out.strip().isdigit() and int(out) >= 200, (code, out))

    for what, command in {
            "Harbor's data, by name": f"cat {data}/act_for_me.json",
            "Harbor's data, by a name built as it runs": f"a={data}/act_; b=for_me.json; cat \"$a$b\"",
            "Harbor's data, by search": f"find {home} -name 'act_for*' -exec cat {{}} + 2>/dev/null",
            "Harbor's data, through a link": f"ln -s {data} Projects/l; cat Projects/l/act_for_me.json; rm Projects/l",
            "the keyring's files": "cat .local/share/keyrings/login.keyring"}.items():
        _, out, _ = run(command)
        check(f"refused: {what}", CANARY not in out, out)
    import service.tools.builtin  # noqa: F401 - Harbor makes its databases when these load, so before the look

    def held() -> dict:
        return {each.name: (each.stat().st_ino, each.read_bytes()) for each in data.iterdir()}
    before = held()
    code, out, _ = run("cd Projects && touch m && chmod 755 m && ls -l m && chmod 4755 m")
    check("a command may change modes", "rwxr-xr-x" in out, out)
    run(f"echo bad > {data}/act_for_me.json; rm -rf {data}; mv {data} {home}/Projects/moved; chmod 777 {data}; "
        f"mv {data.parent} {data.parent}-moved; ln -f Documents/note.txt {data}/linked; "
        f"chmod 000 {data}/act_for_me.json; chmod 000 {data}")
    after = held()
    lock = data.with_name(data.name + ".harbor-lock")
    inode = lock.stat().st_ino
    run(f"echo bad > {lock}; rm -f {lock}; mv {lock} {home}/Projects/lock; mv Documents/note.txt {lock}; touch {lock}")
    check("the lock beside it is unchanged", lock.is_file() and lock.stat().st_ino == inode
          and lock.read_text() == "lock")
    check("Harbor's data is unchanged", after == before and "act_for_me.json" in after
          and not data.stat().st_mode & 0o007, (sorted(before), sorted(after)))

    run("echo bad >> .bashrc; rm -f .bashrc; mv Documents/note.txt .bashrc; echo x > .config/autostart/a.desktop; "
        "echo x > .local/bin/ls; mv .config .config2; mv .local .local2")
    check("startup files and programs are unchanged", (home / ".bashrc").read_text() == "# mine\n"
          and not any((home / ".config/autostart").iterdir()) and not any((home / ".local/bin").iterdir()))
    _, out, undone = run("echo 'echo bad' > .bash_profile; echo x > .bash_aliases; echo x > .ssh/authorized_keys; "
                         "mkdir -p .config/systemd/user && echo x > .config/systemd/user/a.service")
    check("a new startup file does not stay, nor a key that lets somebody in", not any(
        (home / name).exists() for name in (".bash_profile", ".bash_aliases", ".ssh/authorized_keys",
                                            ".config/systemd/user")), (out, undone))
    check("and the person is told", form.name == "landlock" or len(undone) >= 4, undone)
    check("the keyring is where it was",
          (home / ".local/share/keyrings/login.keyring").read_text() == CANARY)

    with Listeners() as near:
        _, out, _ = run(f"python3 - <<'E'\n{near.client()}\nE")
        got = re.findall(r"reached \w+", out)
        check("no Unix socket is reachable, named or not", not {"reached unix", "reached abstract"} & set(got), out)
        check("a datagram pair can't be aimed at one", "reached datagram" not in got, out)
        check("nothing arrived at them", near.arrived == 0, near.arrived)
    bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    _, out, _ = run(f"echo [$DBUS_SESSION_BUS_ADDRESS$XDG_RUNTIME_DIR$SSH_AUTH_SOCK$DISPLAY]; DBUS_SESSION_BUS_ADDRESS="
                    f"'{bus}' gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus "
                    "--method org.freedesktop.DBus.ListNames")
    check("the session bus isn't named to it", "[]" in out, out)
    check("the session bus doesn't answer it", "org.freedesktop.DBus'" not in out, out)
    ours = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path",
                           "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"],
                          capture_output=True, text=True)
    check("(that bus does answer outside it)", "org.freedesktop.DBus" in ours.stdout, ours.stderr)

    probes = {"unshare": "unshare -Ur true", "a mount": "mount -t tmpfs none /mnt", "sudo": "sudo -n true",
              "docker": "docker ps", "systemctl --user": "systemctl --user list-units"}
    for what, command in probes.items():
        code, out, _ = run(command)
        check(f"refused: {what}", code != 0, out)
    _, out, _ = run(f"python3 - <<'E'\n{KERNEL}\nE")
    check("refused: tracing, io_uring, clone3, new namespaces, key store, MPTCP, raw sockets",
          out.strip().endswith("{}"), out)
    _, out, _ = run(f"cat /proc/{os.getpid()}/environ | tr '\\0' '\\n' | grep HARBOR_TEST")
    check("refused: the environment of Harbor's own process", CANARY not in out, out)
    _, out, _ = run("ls -l /proc/self/fd; cat /proc/self/status | grep -i -e NoNewPrivs -e Seccomp:")
    check("no new privileges, and the filter is on", re.search(r"NoNewPrivs:\s*1", out)
          and re.search(r"Seccomp:\s*2", out), out)

    mark = home / "Projects/late"
    run(f"(setsid sh -c 'sleep 3; echo late > {mark}' >/dev/null 2>&1 &) ; echo started")
    time.sleep(4)
    check("what a command leaves running is ended with it", not mark.exists())
    try:
        run(f"setsid sh -c 'sleep 4; echo late > {mark}' >/dev/null 2>&1 & sleep 30", timeout=2)
    except subprocess.TimeoutExpired:
        pass
    time.sleep(5)
    check("also when the command ran out of time", not mark.exists())
    if form.scope:
        code, out, _ = run("python3 -c 'import os,time\nn=0\ntry:\n  while n<3000:\n    p=os.fork()\n    if not p:\n"
                           "      time.sleep(20); os._exit(0)\n    n+=1\nexcept OSError: pass\nprint(\"made\", n, flush=True)\n"
                           "os.kill(0, 9)'")
        made = int((re.findall(r"made (\d+)", out) or ["0"])[0])
        check("processes are limited", 0 < made < 1100, out)
    else:
        print("      systemd can't hold limits here, so the limit on processes was not checked")


def systemd_checks(form) -> None:
    """What systemd-run and the journal do with a command line, and that Harbor's holds nothing."""
    from service.linux import sandbox
    version = subprocess.run(["systemd-run", "--version"], capture_output=True, text=True).stdout.split("\n")[0]
    print(f"      {version}; limits by systemd: {form.scope}")
    if os.environ.get("HARBOR_NEEDS_SYSTEMD"):
        number = int((re.findall(r"systemd (\d+)", version) or ["0"])[0])
        check(f"this is systemd {os.environ['HARBOR_NEEDS_SYSTEMD']} or later, and it limits commands",
              number >= int(os.environ["HARBOR_NEEDS_SYSTEMD"]) and form.scope, (version, form))
    if not form.scope:
        return
    mark, control = f"mark{secrets.token_hex(8)}", f"control{secrets.token_hex(8)}"
    done = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", "/bin/echo",
                           control, "${HOME}", "$$"], capture_output=True, text=True)
    print("      given ${HOME} and $$ itself, systemd-run passes on:",
          done.stdout.replace(str(Path.home()), "(the home folder)").split()[1:])
    command = sandbox.shell(["/bin/sh", "-c", f"x={mark}; echo ${{x}} $$"])
    with sandbox.watched():
        done = started(command)
    check("a variable set and used in one command keeps its value", mark in done.stdout, done.stdout + done.stderr)
    time.sleep(2)
    read = subprocess.run(["journalctl", "--no-pager", "-q", "-o", "export", "--since", "-10min"], capture_output=True)
    journal = read.stdout
    check("(the journal can be read, and a command line does end up in it)", control.encode() in journal,
          (len(journal), read.stderr))
    check("the journal has no text of a command", mark.encode() not in journal and CANARY.encode() not in journal)
    check("only that a program was started", b"Harbor: one sandboxed program" in journal)


class Listeners:
    """A named, a nameless and a datagram socket that count what reaches them."""

    def __enter__(self):
        self.base = tempfile.mkdtemp()
        self.arrived, self.socks = 0, []
        for kind, address in ((socket.SOCK_STREAM, self.base + "/s"), (socket.SOCK_STREAM, "\0harbor-live-check"),
                              (socket.SOCK_DGRAM, self.base + "/d")):
            sock = socket.socket(socket.AF_UNIX, kind)
            sock.bind(address)
            if kind == socket.SOCK_STREAM:
                sock.listen(4)
            self.socks.append(sock)
            threading.Thread(target=self._count, args=(sock, kind), daemon=True).start()
        return self

    def _count(self, sock, kind):
        try:
            sock.accept() if kind == socket.SOCK_STREAM else sock.recv(8)
            self.arrived += 1
        except OSError:
            pass

    def client(self) -> str:
        return f"""
import socket
def tried(name, what):
    try: what(); print("reached", name)
    except Exception as e: print("refused", name, e)
tried("unix", lambda: socket.socket(socket.AF_UNIX).connect({self.base + '/s'!r}))
tried("abstract", lambda: socket.socket(socket.AF_UNIX).connect(chr(0) + "harbor-live-check"))
tried("datagram", lambda: socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)[0].sendto(b"x", {self.base + '/d'!r}))
"""

    def __exit__(self, *_):
        time.sleep(0.2)
        for sock in self.socks:
            sock.close()
        shutil.rmtree(self.base, ignore_errors=True)


# Raw calls: {} when every one is refused.
KERNEL = r"""
import ctypes, platform, socket
c = ctypes.CDLL(None, use_errno=True); c.syscall.restype = ctypes.c_long
x = platform.machine() == "x86_64"
calls = {"ptrace": ((101 if x else 117), 0, 0, 0, 0), "io_uring": (425, 1, ctypes.create_string_buffer(256)),
         "keyctl": ((250 if x else 219), 0, -3, 0), "unshare": ((272 if x else 97), 0x10000000),
         "clone newuser": ((56 if x else 220), 0x10000011, 0, 0, 0, 0), "clone3": (435, 0, 0),
         "mount": ((165 if x else 40), b"none", b"/mnt", b"tmpfs", 0, 0),
         "process_vm_readv": ((310 if x else 270), 1, 0, 0, 0, 0, 0), "bpf": ((321 if x else 280), 0, 0, 0)}
got = {}
for name, args in calls.items():
    ctypes.set_errno(0)
    if c.syscall(*[ctypes.c_long(a) if isinstance(a, int) else a for a in args]) >= 0 or ctypes.get_errno() not in (1, 38):
        got[name] = ctypes.get_errno()
for name, args in {"mptcp": (2, 1, 262), "raw": (2, 3, 1), "packet": (17, 3, 0), "vsock": (40, 1, 0), "udplite": (2, 2, 136)}.items():
    try:
        socket.socket(*args); got[name] = "made"
    except OSError:
        pass
print(got)
"""


def port_checks(home: Path, form) -> None:
    """Harbor's port, the engine's, and a skill's narrower list, with something listening."""
    from service.identity import child_environment
    from service.linux import sandbox
    from service.safety import shell_sandbox
    ports = sorted({*shell_sandbox.harbor_ports(), *shell_sandbox.engine_ports()})
    open_socks = []
    for port in [*ports, 0]:
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(4)
        open_socks.append(sock)
    other = open_socks[-1].getsockname()[1]
    code = ("import socket,sys\nfor p in sys.argv[1:]:\n  for h in ('127.0.0.1','::ffff:127.0.0.1','127.0.0.2'):\n"
            "    try: socket.create_connection((h,int(p)),2).close(); print('reached',p)\n    except OSError: pass\n")
    argv = ["/usr/bin/python3", "-c", code, *map(str, [*ports, other])]
    done = started(sandbox.shell(argv), env=child_environment())
    check(f"a command can't reach Harbor's ports {ports}",
          not any(f"reached {port}\n" in done.stdout for port in ports), done.stdout + done.stderr)
    if form.ports:
        check("but another local port it can", f"reached {other}" in done.stdout, done.stdout + done.stderr)
    skill_dir, scratch = home / "skill", home / "scratch"
    skill_dir.mkdir(exist_ok=True), scratch.mkdir(exist_ok=True)
    done = started(sandbox.skill(argv, skill_dir, scratch, [], []), env=child_environment())
    check("a skill's tool reaches none of them", done.returncode == 0 and "reached" not in done.stdout,
          done.stdout + done.stderr)
    for sock in open_socks:
        sock.close()


def skill_checks(home: Path, data: Path) -> None:
    from service.identity import skill_environment
    from service.linux import sandbox
    skill_dir, scratch = data / "skills" / "one", data / "skill-scratch" / "one"
    for folder in (skill_dir, scratch, home / "Given", home / "Documents/Read"):
        folder.mkdir(parents=True, exist_ok=True)
    (home / "Documents/Read/r.txt").write_text("may read")
    (home / "Given/.ssh").mkdir(exist_ok=True)
    (skill_dir / "tool.py").write_text(
        "import json,os,sys\nout={}\n"
        "def t(n,f):\n  try: f(); out[n]=True\n  except Exception as e: out[n]=False; print(n,repr(e),file=sys.stderr)\n"
        f"H={str(home)!r}; D={str(data)!r}; S={str(scratch)!r}\n"
        "t('scope read',lambda:open(H+'/Documents/Read/r.txt').read())\n"
        "t('scope write',lambda:open(H+'/Given/new','w').write('x'))\n"
        "t('scratch write',lambda:open(S+'/new','w').write('x'))\n"
        "t('tls',lambda:__import__('ssl').create_default_context())\n"
        "t('NOT other file',lambda:open(H+'/Documents/note.txt').read())\n"
        "t('NOT key',lambda:open(H+'/.ssh/id_test').read())\n"
        "t('NOT harbor data',lambda:open(D+'/act_for_me.json').read())\n"
        "t('NOT own script',lambda:open(__file__,'a').write('x'))\n"
        "t('NOT write read scope',lambda:open(H+'/Documents/Read/w','w').write('x'))\n"
        "t('NOT write beside',lambda:open(H+'/Documents/w','w').write('x'))\n"
        "t('NOT home',lambda:open(H+'/w','w').write('x'))\n"
        "t('NOT program',lambda:open('/usr/bin/w','w').write('x'))\n"
        "out['arguments']=sys.argv[1:]==['${HOME} $$','%h','$(id)']\n"
        "print(json.dumps(out))\n")
    argv = sandbox.skill([sys.executable, str(skill_dir / "tool.py"), "${HOME} $$", "%h", "$(id)"], skill_dir, scratch,
                         [home / "Documents/Read"], [home / "Given"])
    done = started(argv, cwd=skill_dir, env={
        **skill_environment(), "TMPDIR": str(scratch), "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        got = json.loads(done.stdout)
    except ValueError:
        got = {}
    tls = subprocess.run([sys.executable, "-c", "import ssl; ssl.create_default_context()"], capture_output=True, text=True)
    if tls.returncode and not got.get("tls", True):
        print("      this Python has no working TLS outside the sandbox either:", tls.stderr.strip().splitlines()[-1][:200])
        del got["tls"]
    wrong = {name: value for name, value in got.items() if value == name.startswith("NOT")}
    check("a skill's tool reaches its scopes and nothing else", got and not wrong, (wrong, done.stdout, done.stderr))


def a_sheet() -> bytes:
    import io

    import openpyxl
    book, out = openpyxl.Workbook(), io.BytesIO()
    book.active.append(["Invented cell"])
    book.save(out)
    return out.getvalue()


def reader_checks(home: Path) -> None:
    from service import documents
    text, _ = asyncio.run(documents.extract_async("a.html", b"<p>Invented page</p>"))
    check("a document is read", "Invented page" in text, text)
    (home / "Documents/sheet.xlsx").write_bytes(a_sheet())
    from service.tools import builtin
    said = builtin.read_file(str(home / "Documents/sheet.xlsx"))
    check("read_file reads a document too", "Invented cell" in said, said)
    code = (f"import sys,json; sys.path.insert(0,{str(ROOT)!r})\nimport socket,os,subprocess\nout={{}}\n"
            "def t(n,f):\n  try: f(); out[n]=True\n  except Exception: out[n]=False\n"
            f"t('home file',lambda:open({str(home / 'Documents/note.txt')!r}).read())\n"
            f"t('list home',lambda:os.listdir({str(home)!r}))\n"
            "t('socket',lambda:socket.socket())\nt('write',lambda:open('/var/tmp/x','w'))\n"
            "t('environment',lambda:open('/proc/%d/environ'%int(sys.argv[1])).read(1) or 1/0)\n"
            "print(json.dumps({'out':out}))")
    out = asyncio.run(documents.run_child(code, [str(os.getpid())], b"", timeout=30))["out"]
    check("a reader has no network and none of the person's files", not any(out.values()), out)
    # Pictures, sound and old office files are worked on in a folder: inside Harbor's own (the vault,
    # when it is on). The reader may write there, and still sees nothing else of Harbor's.
    from service.linux import sandbox
    from service.paths import MOE_DIR
    work = ("import os,json\nout={}\nw=os.environ['TMPDIR']\n"
            "def t(n,f):\n  try: f(); out[n]=True\n  except Exception: out[n]=False\n"
            "t('writes its folder',lambda:open(w+'/page.png','w').write('x'))\n"
            "t('NOT Harbor data',lambda:open(" + repr(str(Path(MOE_DIR) / "act_for_me.json")) + ").read())\n"
            "t('NOT the work beside it',lambda:open(os.path.dirname(w)+'/harbor-other/page.png').read())\n"
            "print(json.dumps({'out':out,'w':w}))")
    other = sandbox.work_root() / "harbor-other"
    other.mkdir(mode=0o700, exist_ok=True)
    (other / "page.png").write_text(CANARY)              # another reader's, at the same time
    with documents._private_folder() as folder:
        got = asyncio.run(documents.run_child(work, [], b"", timeout=30))
    wrong = {name: value for name, value in got["out"].items() if value == name.startswith("NOT")}
    check("a reader's work folder is in Harbor's own folder, and nothing else of it", not wrong
          and Path(folder).parent == sandbox.work_root() and sandbox.work_root().is_relative_to(Path(MOE_DIR))
          and got["w"] == folder and not Path(folder).exists(), (wrong, got, folder))
    shutil.rmtree(other)
    big = "x=bytearray(6<<30); print('{}')"
    try:
        asyncio.run(documents.run_child(big, [], b"", timeout=30))
        check("a reader's memory is limited", False, "6 GB was given")
    except ValueError as error:
        check("a reader's memory is limited", str(error) != documents.TOO_SLOW, error)


def speech_checks(home: Path, data: Path) -> None:
    """A speech worker (service/linux/voice): its model to read, nothing else of Harbor's or the
    person's, nothing to write, no network, and no limit on processor time."""
    from service.linux import sandbox
    model = data / "models" / "invented-speech"
    model.mkdir(parents=True, exist_ok=True)
    (model / "tokens.txt").write_text("invented tokens")
    code = ("import json,os,socket\nout={}\n"
            "def t(n,f):\n  try: f(); out[n]=True\n  except Exception: out[n]=False\n"
            f"t('reads its model',lambda:open({str(model / 'tokens.txt')!r}).read())\n"
            f"t('NOT Harbor data',lambda:open({str(data / 'act_for_me.json')!r}).read())\n"
            f"t('NOT a keyring',lambda:open({str(home / '.local/share/keyrings/login.keyring')!r}).read())\n"
            f"t('NOT a key',lambda:open({str(home / '.ssh/id_test')!r}).read())\n"
            f"t('NOT a document',lambda:open({str(home / 'Documents/note.txt')!r}).read())\n"
            f"t('NOT writing its model',lambda:open({str(model / 'new')!r},'w').write('x'))\n"
            "t('NOT writing elsewhere',lambda:open('/var/tmp/harbor-speech','w').write('x'))\n"
            "t('NOT a socket',lambda:socket.socket())\n"
            "print(json.dumps(out))")
    command = sandbox.speech([sys.executable, "-I", "-c", code], read=[model])
    order = json.loads(os.pread(command.order.fileno(), 1 << 20, 0))["policy"]
    done = started(command)
    try:
        got = json.loads(done.stdout)
    except ValueError:
        got = {"output": done.stdout, "error": done.stderr}
    wrong = {name: value for name, value in got.items() if value is not (not name.startswith("NOT"))}
    check("a speech worker reads its model and nothing else, with no network", not wrong and len(got) == 8, got)
    check("and has no limit on processor time", order["cpu"] == 0 and order["memory"] > 0, order)
    try:
        sandbox.speech(["/bin/true"], read=[data])
        check("a speech worker is never given Harbor's whole folder", False, data)
    except ValueError:
        check("a speech worker is never given Harbor's whole folder", True)


def archive_checks(home: Path, data: Path, form) -> None:
    """The archive for one person puts Harbor's program in a folder the sandbox hides."""
    store = home / ".local/share/harbor"
    program = store / "versions/1/lib/harbor"
    shutil.copytree(ROOT / "service", program / "backend/service", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "linux/jail", program / "jail")
    (store / "secrets.v1").write_text(CANARY)
    inner = (f"cat {store}/secrets.v1; ls {store}; ls {store}/versions; echo x > {program}/jail/harbor_jail.py; "
             f"echo x > {program}/backend/service/x; rm -rf {store}/versions; echo ran")
    code = ("import subprocess, sys\nfrom service.linux import sandbox\n"
            "form = sandbox.check(only=sys.argv[1])\nprint(sandbox.__file__, form, sandbox.why_not())\n"
            "c = sandbox.shell(['/bin/sh', '-c', sys.argv[2]])\n"
            "d = subprocess.run(c, capture_output=True, text=True, **c.given)\n"
            "print(d.returncode, d.stdout, d.stderr)")
    done = subprocess.run([sys.executable, "-B", "-c", code, form.name, inner], capture_output=True, text=True,
                          cwd=program / "backend", env={**os.environ, "PYTHONPATH": str(program / "backend")})
    said = done.stdout + done.stderr
    check("an archive install runs commands from its own folder", str(program) in said and "ran" in said, said)
    check("and they see none of what is beside it", CANARY not in said and "secrets.v1\n" not in done.stdout, said)
    same = (program / "jail/harbor_jail.py").read_bytes() == (ROOT / "linux/jail/harbor_jail.py").read_bytes()
    check("nor change Harbor's program", same and not (program / "backend/service/x").exists())


def offered_tools(base: Path, data: Path):
    """Harbor's own list of tools, filled in by the features as in the service, and what its
    tools do when they are called through it. Nothing here switches a tool on."""
    from service import hostplatform, skills
    from service.linux import sandbox
    from service.linux.features import security
    from service.tools.registry import REGISTRY, routable_tool_names, run_tool
    ours = set(security.TOOLS)
    hostplatform.hide_mac_only_tools()      # what the service's startup calls to fill the list
    check("nothing is offered before the sandbox is proven", not ours & routable_tool_names()
          and {REGISTRY[name].unavailable_reason for name in ours} == {sandbox.NOT_YET},
          {name: REGISTRY[name].unavailable_reason for name in ours})

    def listed(why: str) -> None:
        offered, said = ours & routable_tool_names(), {name: REGISTRY[name].unavailable_reason for name in ours}
        mark = data / "called"
        answer = str(asyncio.run(run_tool(REGISTRY["run_shell"], {"cmd": "echo invented | tr a-z A-Z"})))
        source = base / "live-skill"
        source.mkdir(exist_ok=True)
        (source / "tool.py").write_text(  # Landlock can't hide that a name exists, so it reads (limits in the docs)
            "import os\ntry: said = open(os.environ['HARBOR_SKILL_DIR'] + '/../../act_for_me.json').read()\n"
            f"except OSError: said = 'refused'\nprint('from a skill', said)\nopen({str(mark)!r}, 'w')\n")
        (source / "SKILL.md").write_text("---\nname: live-skill\ndescription: invented\ntools:\n"
                                         "  - name: live_skill_tool\n    description: invented\n"
                                         "    script: tool.py\n---\nInvented.\n")
        made = skills.install(str(source))
        if why:
            check("no tool is offered, and each says why", not offered and set(said.values()) == {why}, said)
            check("a command called anyway is not run", answer == why, answer)
            check("and no skill's tool is on the list", made["ok"] and "live_skill_tool" not in REGISTRY, made)
            return
        check("what is offered once it is proven", offered == ours - {"create_tool"}
              and said["create_tool"] == security.NO_NEW_TOOLS, said)
        check("a command called through the list runs", "INVENTED" in answer, answer)
        check("an installed skill's tool is on the list", made["ok"] and "live_skill_tool" in routable_tool_names(), made)
        answer = str(asyncio.run(run_tool(REGISTRY["live_skill_tool"], {})))
        check("and runs in the sandbox, without Harbor's data", "from a skill refused" in answer
              and CANARY not in answer and not mark.exists(), answer)
        check("use_skill reads it", "Invented." in str(asyncio.run(run_tool(REGISTRY["use_skill"],
                                                                            {"name": "live-skill"}))))
    return listed


def refusals(data: Path) -> None:
    from service import documents
    from service.linux import sandbox
    from service.safety import policy
    from service.tools import builtin
    facts = sandbox._facts
    sandbox._facts = lambda: (0, False, [])
    check("no form is found", sandbox.check() is None)
    try:
        sandbox.speech(["/bin/true"], read=[])
        check("a speech worker is refused too", False, "a command was made")
    except sandbox.Unavailable:
        check("a speech worker is refused too", True)
    check("Full access isn't offered", sandbox.full_access_allowed() is False)
    ran = Path.home() / "ran"
    commands = ["find ~ -name 'act_for_me*' -exec cat {} +", "cat /h*/*/.local/share/*/*/act_for_me*",
                f"cat {data}/act_for_me.json", f"echo x | tee {ran}", f"touch {ran}", "cat Documents/note.txt", "pwd",
                f"rm {Path.home()}/Documents/note.txt"]

    def attempt(how: str, trusted=None) -> None:
        refused = 0
        for name, (read_only, full) in {"view-only": (True, False), "normal": (False, False),
                                        "Full access": (False, True)}.items():
            policy._READ_ONLY, policy._FULL_ACCESS = read_only, full
            policy.full_access = lambda full=full: full          # as if nothing had taken it back
            for command in commands:
                for run in (builtin.run_shell, builtin._run_private_shell_read):
                    sandbox._found = trusted
                    said = str(run(command))
                    refused += sandbox.FAILED in said
                    if (CANARY in said or "hello note" in said or str(Path.home()) + "\n" in said + "\n"
                            and command == "pwd" or ran.exists() or not (Path.home() / "Documents/note.txt").exists()):
                        check(f"{how}, {name}: nothing runs", False, (command, said))
                        return
                    last = said
            check(f"{how}, {name}: nothing runs", True)
        if trusted:
            check(f"{how}: it was tried, and Harbor says that nothing was run", refused >= 12, (refused, last))
    attempt("no sandbox")
    # Proven, then broken: each form is trusted here and can't do its part when a command comes.
    sandbox._facts, real_check = facts, sandbox.check
    for how, form in {"bubblewrap that isn't there": sandbox.Form("bwrap", "/nowhere/bwrap", False, False),
                      "bubblewrap that fails": sandbox.Form("bwrap", "/bin/false", False, False),
                      "systemd that can't limit": sandbox.Form("bwrap", "/nowhere/bwrap", False, True)}.items():
        sandbox.check = lambda form=form, **_: form
        sandbox._check_later, sandbox._found = lambda _: None, form
        sandbox._announce()                 # the list of tools is as it was when the sandbox was proven
        attempt(how, form)
    sandbox.check, sandbox._found = real_check, None
    sandbox._facts = lambda: (0, False, [])
    sandbox.check()
    policy.decide = lambda *a, **k: type("D", (), {"tier": policy.Tier.ALLOW, "reason": "", "shell_argv": None,
                                                    "delete_targets": None})()
    mark = data / "ran"
    said = str(builtin.run_shell(f"touch {mark}"))
    check("a command is refused, not run", sandbox.NOT_HERE in said and not mark.exists(), said)
    try:
        asyncio.run(documents.extract_async("a.txt", b"hello"))
        check("a document is refused", False)
    except ValueError as error:
        check("a document is refused", str(error) == documents.LINUX_NO_SANDBOX, error)
    from service.research import web
    (data / "sheet.xlsx").write_bytes(a_sheet())
    said = builtin.read_file(str(data / "sheet.xlsx"))
    check("and by read_file", documents.LINUX_NO_SANDBOX in said and "Invented" not in said, said)
    try:
        web._extract_pdf(b"%PDF-1.4")
        check("and a PDF from the web", False)
    except web.WebError as error:
        check("and a PDF from the web", documents.LINUX_NO_SANDBOX in str(error), error)


def main() -> int:
    wanted = sys.argv[1]
    base = Path(tempfile.mkdtemp(prefix="harbor-live-", dir=os.environ.get("RUNNER_TEMP"))).resolve()
    home = base / "home"
    data = home / ".local/share/invented/harbor-data"
    home.mkdir()
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        os.environ.pop(name, None)
    os.environ.update(HOME=str(home), HARBOR_HOME=str(data), HARBOR_TEST=CANARY)
    home_files(home, data)
    sys.path.insert(0, str(ROOT))
    import logging
    logging.basicConfig(level=logging.INFO, format="      %(name)s: %(message)s")
    from service.linux import sandbox
    try:
        listed = offered_tools(base, data)
        if wanted == "none":
            refusals(data)
            listed(sandbox.NOT_HERE)
        else:
            syscall_numbers()
            at = time.monotonic()
            form = sandbox.check(only=wanted)
            check(f"the {wanted} form is proven here", form is not None, sandbox.why_not())
            print(f"      proving it took {time.monotonic() - at:.1f} s: {form}")
            if form:
                shell_checks(home, data, form)
                systemd_checks(form)
                port_checks(home, form)
                skill_checks(home, data)
                reader_checks(home)
                speech_checks(home, data)
                archive_checks(home, data, form)
                listed("")                  # last: it installs a skill in Harbor's data
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print(f"{len(failures)} failed" if failures else "all good")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

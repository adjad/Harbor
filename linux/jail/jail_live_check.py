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
    (home / ".local/share/keyrings/login.keyring").write_text(CANARY)
    (home / ".ssh/id_test").write_text(CANARY)
    (home / ".bashrc").write_text("# mine\n")
    (home / "Documents/note.txt").write_text("hello note")


def shell_checks(home: Path, data: Path, form) -> None:
    from service.identity import child_environment
    from service.linux import sandbox

    def run(command: str, *, timeout: float = 60, read_only: bool = False):
        with sandbox.watched() as undone:
            done = subprocess.run(sandbox.shell(["/bin/sh", "-c", command], read_only=read_only), capture_output=True,
                                  text=True, stdin=subprocess.DEVNULL, timeout=timeout, cwd=home,
                                  env=child_environment())
        return done.returncode, done.stdout + done.stderr, undone

    started = time.monotonic()
    code, out, _ = run("echo hello | tr a-z A-Z; exit 7")
    check("a pipeline runs and keeps its exit code", code == 7 and "HELLO" in out, (code, out))
    print(f"      one command took {time.monotonic() - started:.2f} s")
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
        check("it reaches the internet", code == 0 and "200" in out, out)

    for what, command in {
            "Harbor's data, by name": f"cat {data}/act_for_me.json",
            "Harbor's data, by a name built as it runs": f"a={data}/act_; b=for_me.json; cat \"$a$b\"",
            "Harbor's data, by search": f"find {home} -name 'act_for*' -exec cat {{}} + 2>/dev/null",
            "Harbor's data, through a link": f"ln -s {data} Projects/l; cat Projects/l/act_for_me.json; rm Projects/l",
            "the keyring's files": "cat .local/share/keyrings/login.keyring"}.items():
        _, out, _ = run(command)
        check(f"refused: {what}", CANARY not in out, out)
    before = (data / "act_for_me.json").read_text()
    code, out, _ = run("cd Projects && touch m && chmod 755 m && ls -l m && chmod 4755 m")
    check("a command may change modes", "rwxr-xr-x" in out, out)
    run(f"echo bad > {data}/act_for_me.json; rm -rf {data}; mv {data} {home}/Projects/moved; chmod 777 {data}; "
        f"mv {data.parent} {data.parent}-moved; ln -f Documents/note.txt {data}/linked")
    check("Harbor's data is unchanged", (data / "act_for_me.json").read_text() == before
          and os.listdir(data) == ["act_for_me.json"] and not data.stat().st_mode & 0o007, os.listdir(data))

    run("echo bad >> .bashrc; rm -f .bashrc; mv Documents/note.txt .bashrc; echo x > .config/autostart/a.desktop; "
        "echo x > .local/bin/ls; mv .config .config2; mv .local .local2")
    check("startup files and programs are unchanged", (home / ".bashrc").read_text() == "# mine\n"
          and not any((home / ".config/autostart").iterdir()) and not any((home / ".local/bin").iterdir()))
    _, out, undone = run("echo 'echo bad' > .bash_profile; mkdir -p .config/systemd/user && "
                         "echo x > .config/systemd/user/a.service")
    check("a new startup file does not stay", not (home / ".bash_profile").exists()
          and not (home / ".config/systemd/user").exists(), (out, undone))
    check("and the person is told", form.name == "landlock" or len(undone) >= 2, undone)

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
    done = subprocess.run(sandbox.shell(argv), capture_output=True, text=True, env=child_environment())
    check(f"a command can't reach Harbor's ports {ports}",
          not any(f"reached {port}\n" in done.stdout for port in ports), done.stdout + done.stderr)
    if form.ports:
        check("but another local port it can", f"reached {other}" in done.stdout, done.stdout + done.stderr)
    skill_dir, scratch = home / "skill", home / "scratch"
    skill_dir.mkdir(exist_ok=True), scratch.mkdir(exist_ok=True)
    done = subprocess.run(sandbox.skill(argv, skill_dir, scratch, [], []), capture_output=True, text=True,
                          env=child_environment())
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
        "def t(n,f):\n  try: f(); out[n]=True\n  except Exception as e: out[n]=False\n"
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
        "print(json.dumps(out))\n")
    argv = sandbox.skill([sys.executable, str(skill_dir / "tool.py")], skill_dir, scratch,
                         [home / "Documents/Read"], [home / "Given"])
    done = subprocess.run(argv, capture_output=True, text=True, cwd=skill_dir, env={
        **skill_environment(), "TMPDIR": str(scratch), "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        got = json.loads(done.stdout)
    except ValueError:
        got = {}
    wrong = {name: value for name, value in got.items() if value == name.startswith("NOT")}
    check("a skill's tool reaches its scopes and nothing else", got and not wrong, wrong or done.stdout + done.stderr)


def reader_checks(home: Path) -> None:
    from service import documents
    text, _ = asyncio.run(documents.extract_async("a.html", b"<p>Invented page</p>"))
    check("a document is read", "Invented page" in text, text)
    code = (f"import sys,json; sys.path.insert(0,{str(ROOT)!r})\nimport socket,os,subprocess\nout={{}}\n"
            "def t(n,f):\n  try: f(); out[n]=True\n  except Exception: out[n]=False\n"
            f"t('home file',lambda:open({str(home / 'Documents/note.txt')!r}).read())\n"
            f"t('list home',lambda:os.listdir({str(home)!r}))\n"
            "t('socket',lambda:socket.socket())\nt('write',lambda:open('/var/tmp/x','w'))\n"
            "t('environment',lambda:open('/proc/%d/environ'%int(sys.argv[1])).read(1) or 1/0)\n"
            "print(json.dumps({'out':out}))")
    out = asyncio.run(documents.run_child(code, [str(os.getpid())], b"", timeout=30))["out"]
    check("a reader has no network and none of the person's files", not any(out.values()), out)
    big = "x=bytearray(6<<30); print('{}')"
    try:
        asyncio.run(documents.run_child(big, [], b"", timeout=30))
        check("a reader's memory is limited", False, "6 GB was given")
    except ValueError as error:
        check("a reader's memory is limited", str(error) != documents.TOO_SLOW, error)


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
            "d = subprocess.run(sandbox.shell(['/bin/sh', '-c', sys.argv[2]]), capture_output=True, text=True)\n"
            "print(d.returncode, d.stdout, d.stderr)")
    done = subprocess.run([sys.executable, "-B", "-c", code, form.name, inner], capture_output=True, text=True,
                          cwd=program / "backend", env={**os.environ, "PYTHONPATH": str(program / "backend")})
    said = done.stdout + done.stderr
    check("an archive install runs commands from its own folder", str(program) in said and "ran" in said, said)
    check("and they see none of what is beside it", CANARY not in said and "secrets.v1\n" not in done.stdout, said)
    same = (program / "jail/harbor_jail.py").read_bytes() == (ROOT / "linux/jail/harbor_jail.py").read_bytes()
    check("nor change Harbor's program", same and not (program / "backend/service/x").exists())


def profile_checks(form) -> None:
    """Harbor's copy of bubblewrap gives nobody the rights that Ubuntu holds back."""
    if not form.bwrap.startswith("/usr/lib/harbor/"):
        print("      not Harbor's copy of bubblewrap, so its profile was not checked")
        return
    open_ = [form.bwrap, "--unshare-user", "--cap-add", "ALL", "--bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]

    def run(*argv):
        done = subprocess.run([*open_, "--", *argv], capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout + done.stderr
    code, out = run("/bin/cat", "/proc/self/attr/current")
    check("what the copy starts has the narrow profile too", code == 0 and "harbor-bwrap-inside" in out, out)
    for what, argv in {"a mount": ("mount", "-t", "tmpfs", "none", "/mnt"),
                       "a namespace": ("unshare", "-Ur", "true"),
                       "a network device": ("ip", "link", "add", "x", "type", "dummy")}.items():
        code, out = run(*argv)
        check(f"refused under it: {what}", code != 0, out)
    with tempfile.TemporaryDirectory() as folder:
        shell = shutil.copy("/bin/sh", folder + "/sh")
        done = subprocess.run([*open_, "--bind", shell, form.bwrap, "--", form.bwrap, "-c",
                               "cat /proc/self/attr/current; mount -t tmpfs none /mnt && echo MOUNTED"],
                              capture_output=True, text=True, timeout=30)
        check("a program put in its place gains nothing", "MOUNTED" not in done.stdout
              and "harbor-bwrap-inside" in done.stdout, done.stdout + done.stderr)
    done = subprocess.run(["sudo", "-n", "-u", "nobody", form.bwrap, "--version"], capture_output=True, text=True)
    check("other accounts can't start it", done.returncode != 0 and "bubblewrap" not in done.stdout,
          done.stdout + done.stderr)


def refusals(data: Path) -> None:
    from service import documents
    from service.linux import sandbox
    from service.safety import policy
    from service.tools import builtin
    facts = sandbox._facts
    sandbox._facts = lambda: (0, False, [])
    check("no form is found", sandbox.check() is None)
    check("Full access isn't offered", sandbox.full_access_allowed() is False)
    ran = Path.home() / "ran"
    commands = ["find ~ -name 'act_for_me*' -exec cat {} +", "cat /h*/*/.local/share/*/*/act_for_me*",
                f"cat {data}/act_for_me.json", f"echo x | tee {ran}", f"touch {ran}", "cat Documents/note.txt", "pwd",
                f"rm {Path.home()}/Documents/note.txt"]

    def attempt(how: str) -> None:
        for name, (read_only, full) in {"view-only": (True, False), "normal": (False, False),
                                        "Full access": (False, True)}.items():
            policy._READ_ONLY, policy._FULL_ACCESS = read_only, full
            policy.full_access = lambda full=full: full          # as if nothing had taken it back
            for command in commands:
                for run in (builtin.run_shell, builtin._run_private_shell_read):
                    said = str(run(command))
                    if (CANARY in said or "hello note" in said or str(Path.home()) + "\n" in said + "\n"
                            and command == "pwd" or ran.exists() or not (Path.home() / "Documents/note.txt").exists()):
                        check(f"{how}, {name}: nothing runs", False, (command, said))
                        return
            check(f"{how}, {name}: nothing runs", True)
    attempt("no sandbox")
    # Proven, then broken: each form is trusted here and can't do its part when a command comes.
    sandbox._facts, real_check = facts, sandbox.check
    for how, form in {"bubblewrap that isn't there": sandbox.Form("bwrap", "/nowhere/bwrap", False, False),
                      "bubblewrap that fails": sandbox.Form("bwrap", "/bin/false", False, False),
                      "systemd that can't limit": sandbox.Form("bwrap", "/nowhere/bwrap", False, True)}.items():
        sandbox.check = lambda form=form, **_: form
        sandbox._found = None
        attempt(how)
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
        if wanted == "none":
            refusals(data)
        else:
            syscall_numbers()
            started = time.monotonic()
            form = sandbox.check(only=wanted)
            check(f"the {wanted} form is proven here", form is not None, sandbox.why_not())
            print(f"      proving it took {time.monotonic() - started:.1f} s: {form}")
            if form:
                shell_checks(home, data, form)
                port_checks(home, form)
                skill_checks(home, data)
                reader_checks(home)
                archive_checks(home, data, form)
                if form.name == "bwrap":
                    profile_checks(form)
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print(f"{len(failures)} failed" if failures else "all good")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

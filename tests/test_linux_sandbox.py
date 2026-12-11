"""The Linux command sandbox: its rules, and that nothing runs without it.

What the kernel does with the rules is checked on a real Ubuntu by
linux/jail/jail_live_check.py (linux-security.yml). Here the system-call filter is run
through a small interpreter, and the command lines are read.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import struct
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock
from types import SimpleNamespace

import pytest

from service import hostplatform
from service.linux import sandbox as S

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("harbor_jail", ROOT / "linux/jail/harbor_jail.py")
jail = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(jail)

BWRAP = S.Form("bwrap", "/usr/bin/bwrap", True, True)
LANDLOCK = S.Form("landlock", "/usr/bin/bwrap", True, False)
ALLOW, EPERM, ENOSYS = jail.ALLOW, jail._deny(), jail._deny(38)


@pytest.fixture
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(S, "_found", None)
    monkeypatch.setattr(S, "_checked_at", None)
    monkeypatch.setattr(S, "_why", "")
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(name, raising=False)
    home = (tmp_path / "home").resolve()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("service.paths.MOE_DIR", home / ".moe")
    # check() announces its answer to the feature files, which tests start without.
    monkeypatch.setattr(S, "_announce", lambda: None)
    return home


@pytest.fixture
def ready(linux, monkeypatch):
    monkeypatch.setattr(S, "_found", BWRAP)
    return linux


@pytest.fixture
def none_works(linux, monkeypatch):
    monkeypatch.setattr(S, "check", lambda **_: None)
    return linux


def policy_of(argv):
    return json.loads(argv[4]), argv[6:]


# -- the system-call filter ----------------------------------------------------------------

def run_filter(machine, network, bwrap, name, *args, arch=None, number=None):
    rules = jail.seccomp_rules(machine, network=network, bwrap=bwrap)
    numbers = {**jail.SYSCALLS[machine], **jail.SHARED}
    data = struct.pack("<IIQ6Q", numbers[name] if number is None else number, arch or jail.AUDIT_ARCH[machine], 0,
                       *[arg & (1 << 64) - 1 for arg in (*args, *[0] * (6 - len(args)))])
    at, a = 0, 0
    while True:
        code, yes, no, value = rules[at]
        at += 1
        if code == jail._LD:
            a = struct.unpack_from("<I", data, value)[0]
        elif code == jail._AND:
            a &= value
        elif code == jail._RET:
            return value
        else:
            hit = {jail._JEQ: a == value, jail._JGE: a >= value, jail._JSET: bool(a & value)}[code]
            at += yes if hit else no


MACHINES = pytest.mark.parametrize("machine", ["x86_64", "aarch64"])


@MACHINES
def test_filter_refuses_every_way_to_a_unix_socket(machine):
    for network in (True, False):
        for kind in (1, 2, 5, 1 | 0x80000, 2 | 0x800):
            assert run_filter(machine, network, True, "socket", 1, kind, 0) == EPERM
        assert run_filter(machine, network, True, "socket", (1 << 32) | 1, 1, 0) == EPERM
        assert run_filter(machine, network, True, "socketpair", 1, 1 | 0x80000, 0) == ALLOW
        assert run_filter(machine, network, True, "socketpair", 1, 5, 0) == ALLOW
        assert run_filter(machine, network, True, "socketpair", 1, 2, 0) == EPERM      # can be aimed at a name
        assert run_filter(machine, network, True, "socketpair", 2, 1, 0) == EPERM
        for name in ("io_uring_setup", "io_uring_enter", "io_uring_register"):
            assert run_filter(machine, network, True, name) == EPERM


@MACHINES
def test_filter_lets_only_plain_internet_sockets_through(machine):
    def sock(*args, network=True):
        return run_filter(machine, network, True, "socket", *args)
    for family in (2, 10):
        assert {sock(family, 1, 0), sock(family, 1 | 0x80800, 6), sock(family, 2, 0), sock(family, 2, 17),
                sock(family, 2, 1), sock(family, 2, 58)} == {ALLOW}
        assert {sock(family, 1, 262), sock(family, 1, 132), sock(family, 1, 256), sock(family, 2, 136),
                sock(family, 3, 1), sock(family, 5, 132)} == {EPERM}
    assert sock(16, 3, 0) == ALLOW and sock(16, 3, 9) == EPERM
    assert {sock(family, 1, 0) for family in (0, 3, 17, 40, 38, 43)} == {EPERM}
    assert {sock(family, 1, 0, network=False) for family in (1, 2, 10, 16, 17)} == {EPERM}


@MACHINES
def test_filter_refuses_the_kernel_doors(machine):
    for name in jail.NEVER:
        if name in {**jail.SYSCALLS[machine], **jail.SHARED}:
            assert run_filter(machine, True, True, name) == EPERM, name
    assert run_filter(machine, True, True, "clone", 0x11) == ALLOW
    assert run_filter(machine, True, True, "clone", 0x3D0F00) == ALLOW                 # a thread
    for flag in (0x02000000, 0x04000000, 0x08000000, 0x10000000, 0x20000000, 0x40000000, 0x00020000):
        assert run_filter(machine, True, True, "clone", flag | 0x11) == EPERM
    assert run_filter(machine, True, True, "clone3") == ENOSYS
    assert run_filter(machine, True, True, "ioctl", 0, 0x5412) == EPERM
    assert run_filter(machine, True, True, "ioctl", 0, (7 << 32) | 0x5412) == EPERM
    assert run_filter(machine, True, True, "ioctl", 0, 0x5401) == ALLOW
    for name, place in (("sendto", 3), ("sendmsg", 2), ("sendmmsg", 3)):
        assert run_filter(machine, True, True, name, *[0] * place, 0x20004000) == EPERM
        assert run_filter(machine, True, True, name, *[0] * place, 0x4000) == ALLOW
    assert run_filter(machine, True, True, "fchownat") == ALLOW
    assert run_filter(machine, True, False, "fchownat") == EPERM
    for name in ("fchmodat", "fchmodat2"):
        assert run_filter(machine, True, True, name, 0, 0, 0o4777) == ALLOW
        assert run_filter(machine, True, False, name, 0, 0, 0o664) == ALLOW
        for mode in (0o777, 0o666, 0o4755, 0o2755):
            assert run_filter(machine, True, False, name, 0, 0, mode) == EPERM


def test_filter_refuses_other_numberings_and_newer_calls():
    assert run_filter("x86_64", True, True, "socket", 2, 1, arch=0x40000003) == EPERM      # 32-bit
    assert run_filter("x86_64", True, True, "socket", number=0x40000000 | 41) == ENOSYS    # x32
    assert run_filter("x86_64", True, True, "socket", number=jail.LAST_KNOWN_SYSCALL + 1) == ENOSYS
    assert run_filter("x86_64", True, True, "socket", number=0) == ALLOW                   # read()
    with pytest.raises(jail.Refused):
        jail.seccomp_rules("riscv64", network=False, bwrap=True)


# -- the policy ------------------------------------------------------------------------------

def good(**changes):
    argv = S._command(BWRAP, ["/bin/true"], cwd="/")
    return {**json.loads(argv[4]), **changes}


@pytest.mark.parametrize("change", [
    {"form": "other"}, {"view": "all"}, {"net": "yes"}, {"hide": ["relative"]}, {"hide": ["/a/../b"]}, {"hide": ["/"]},
    {"hide": [1]}, {"hide": "/a"}, {"ports": [0]}, {"ports": ["80"]}, {"ports": [True]}, {"bwrap": "/tmp/bwrap"},
    {"memory": -1}, {"memory": True}, {"names": 1}, {"surprise": 1}, {"freeze": ["/a\0b"]}])
def test_a_policy_that_is_not_understood_is_refused(change):
    assert jail._policy(json.dumps(good()))
    with pytest.raises(jail.Refused):
        jail._policy(json.dumps(good(**change)))


def test_a_policy_with_a_rule_missing_is_refused():
    for name in good():
        with pytest.raises(jail.Refused):
            jail._policy(json.dumps({key: value for key, value in good().items() if key != name}))
    for text in ("", "[]", "null", "{"):
        with pytest.raises(jail.Refused):
            jail._policy(text)


def test_carving_leaves_out_what_is_there_and_what_is_not_yet(tmp_path):
    for name in ("a/x", "a/y", "b", "c"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "a")
    top = str(tmp_path)
    assert jail.carve(top, []) == [top]
    assert jail.carve(top, ["/elsewhere"]) == [top]
    assert jail.carve(top + "/a", [top]) == []
    assert set(jail.carve(top, [top + "/a/x"])) == {top + "/a/y", top + "/b", top + "/c", top + "/link"}
    assert set(jail.carve(top, [top + "/new/deep"])) == {top + "/a", top + "/b", top + "/c", top + "/link"}
    assert jail.carve(top, [top + "/ab"]) != [top]          # not fooled by a shared beginning
    assert top + "/a" in jail.carve(top, [top + "/ab"])


def test_harbor_s_program_is_put_back_inside_a_hidden_folder(tmp_path):
    """install.sh keeps it in ~/.local/share/harbor, beside the passwords and the vault."""
    store, program = tmp_path / "harbor", tmp_path / "harbor/versions/1"
    program.mkdir(parents=True)
    argv = jail.bwrap_argv(good(view="host", hide=[str(store)], give=[str(program)]), ["inner"])
    at = argv.index("--perms")
    assert argv[at:at + 9] == ["--perms", "0111", "--tmpfs", str(store), "--ro-bind", str(program), str(program),
                               "--remount-ro", str(store)]


def test_only_program_folders_inside_a_hidden_one_are_put_back(ready, monkeypatch):
    store = Path.home() / ".local/share/harbor"
    inside, outside = store / "versions/1/lib", ready / "elsewhere"
    for folder in (inside, outside):
        folder.mkdir(parents=True, exist_ok=True)
    # A folder that holds the data, or is it, is never handed back.
    monkeypatch.setattr(S, "program_roots", lambda: [inside, outside, store, store.parent])
    policy, _ = policy_of(S.shell(["true"]))
    assert policy["give"] == [os.path.realpath(inside)]


def test_bubblewrap_covers_after_it_opens(tmp_path):
    hidden, frozen = tmp_path / "up/hidden", tmp_path / "up/rc"
    hidden.mkdir(parents=True)
    frozen.write_text("")
    argv = jail.bwrap_argv(good(view="host", hide=[str(hidden), str(hidden / "deeper")],
                                freeze=[str(frozen), str(tmp_path / "missing")]), ["inner"])
    opened = argv.index("--bind")
    assert argv[opened:opened + 3] == ["--bind", "/", "/"]
    cover = argv.index("--tmpfs", argv.index(str(frozen)))
    assert argv[cover - 2:cover + 4] == ["--perms", "0000", "--tmpfs", str(hidden), "--remount-ro", str(hidden)]
    assert argv.index("--ro-bind") > argv.index(str(tmp_path / "up"))     # the folder above is pinned first
    assert str(hidden / "deeper") not in argv and str(tmp_path / "missing") not in argv
    for flag in ("--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid", "--unshare-ipc",
                 "--unshare-net"):
        assert flag in argv
    assert argv[-2:] == ["--", "inner"]
    assert "--unshare-net" not in jail.bwrap_argv(good(view="host", net="only", ports=[80]), ["inner"])


def test_bubblewrap_empty_view_holds_only_what_is_named(tmp_path):
    for name in ("give", "work", "read/secret", "write/rc.d", "write/ok"):
        (tmp_path / name).mkdir(parents=True)
    top = str(tmp_path)
    argv = jail.bwrap_argv(good(read=[top + "/read"], write=[top + "/write"], give=[top + "/give"],
                                work=[top + "/work"], hide=[top + "/read/secret"], freeze=[top + "/write/rc.d"]), ["x"])
    pairs = {(argv[i], argv[i + 1]) for i in range(len(argv) - 1) if argv[i + 1].startswith(top)}
    assert ("--bind", top + "/write/ok") in pairs and ("--bind", top + "/work") in pairs
    assert ("--ro-bind", top + "/write/rc.d") in pairs and ("--ro-bind", top + "/give") in pairs
    assert not any(path in (top + "/read", top + "/write", top + "/read/secret") for _, path in pairs)
    assert argv[argv.index("--chdir") - 2:argv.index("--chdir")] == ["--remount-ro", "/"]
    assert ("--bind", "/") not in {(argv[i], argv[i + 1]) for i in range(len(argv) - 1)}


def test_a_form_is_proven_with_the_rules_that_will_be_used(ready, monkeypatch):
    """All of them: without `give`, an archive install's helper was out of its own reach."""
    rules = {"view": "host", "hide": ["/a/store"], "freeze": ["/a/rc"], "give": ["/a/store/program"]}
    asked = []
    monkeypatch.setattr(S, "_shell_rules", lambda: rules)
    monkeypatch.setattr(S, "_command", lambda form, argv, **given: asked.append(given) or ["true"])
    monkeypatch.setattr(S.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "no"))
    listening = MagicMock()
    listening.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 9)
    monkeypatch.setattr(S.socket, "socket", lambda *a: listening)
    assert S._try(S.Form("bwrap", "/usr/bin/bwrap", True, False)) == "exit 1: no"
    given = asked[0]
    for name, value in rules.items():
        assert value == given[name] if isinstance(value, str) else {*value} <= {*given[name]}, name


# -- what each kind of program is given ---------------------------------------------------------

def test_a_shell_command_is_kept_from_harbors_data_and_the_keyring(ready):
    (ready / ".bashrc").write_text("")
    policy, argv = policy_of(S.shell(["/bin/sh", "-c", "true"]))
    assert argv == ["/bin/sh", "-c", "true"]
    for place in (".moe", ".local/share/harbor", ".local/share/keyrings", ".config/harbor", ".cache/harbor"):
        assert str(ready / place) in policy["hide"]
    assert str(ready / ".bashrc") in policy["freeze"] and str(ready / ".local/bin") in policy["freeze"]
    assert str(ROOT / "service") in policy["freeze"]
    lock = str(ready / ".moe.harbor-lock")              # without it a second Harbor could start on this data
    assert lock in policy["freeze"]
    assert lock in policy_of(S.skill(["true"], ready / "s", ready / "w", [], []))[0]["freeze"]
    assert policy["net"] == "except" and 8765 in policy["ports"] and 8000 in policy["ports"]
    assert not policy["names"] and (ready / ".moe").is_dir()
    looking, _ = policy_of(S.shell(["/bin/ls"], read_only=True))
    assert looking["net"] == "none" and looking["names"]


def test_a_folder_moved_behind_a_link_is_still_covered(ready, monkeypatch):
    (ready / "disk/real").mkdir(parents=True)
    (ready / ".moe").symlink_to(ready / "disk/real")
    policy, _ = policy_of(S.shell(["/bin/true"]))
    assert str(ready / "disk/real") in policy["hide"]
    assert str(ready / ".moe") in policy["freeze"]          # the link itself may not be changed


def test_without_port_rules_there_is_no_network(ready, monkeypatch):
    monkeypatch.setattr(S, "_found", S.Form("bwrap", "/usr/bin/bwrap", False, False))
    assert policy_of(S.shell(["/bin/true"]))[0]["net"] == "none"
    assert policy_of(S.skill(["/bin/true"], ready, ready, [], []))[0]["net"] == "none"


def test_a_skill_gets_its_scopes_and_no_more(ready):
    for name in ("one", "scratch", "In", "Out"):
        (ready / name).mkdir()
    policy, _ = policy_of(S.skill(["/bin/true"], ready / "one", ready / "scratch", [ready / "In"], [ready / "Out"]))
    assert (policy["view"], policy["net"], policy["ports"]) == ("empty", "only", [53, 80, 443])
    assert policy["read"] == [str(ready / "In")] and policy["write"] == [str(ready / "Out")]
    assert policy["work"] == [str(ready / "scratch")] and str(ready / "one") in policy["give"]
    assert str(ready / ".ssh") in policy["hide"] and str(ready / ".moe") in policy["hide"]
    assert not any(Path(path) in (ready, ready.parent, Path("/")) for path in policy["give"])


def test_a_reader_gets_its_work_folder_and_no_network(ready):
    (ready / "work").mkdir()
    policy, _ = policy_of(S.reader(["/bin/true"], str(ready / "work"), read=[ready / "models"]))
    assert (policy["view"], policy["net"], policy["write"], policy["read"]) == ("empty", "none", [], [])
    assert policy["work"] == [str(ready / "work")] and str(ready / "models") in policy["give"]
    assert policy["memory"] and policy["tasks"] and policy["cpu"]


# -- what a command leaves behind ------------------------------------------------------------------

def test_a_new_startup_file_is_moved_aside(ready):
    (ready / ".bashrc").write_text("mine")
    with S.watched() as said:
        (ready / ".bash_profile").write_text("theirs")
        (ready / "ordinary").write_text("kept")
    assert not (ready / ".bash_profile").exists() and (ready / "ordinary").exists()
    assert len(said) == 1 and ".bash_profile" in said[0]
    assert [p.read_text() for p in ready.glob(".bash_profile.set-aside-*")] == ["theirs"]
    with S.watched() as said:
        pass
    assert said == []


def test_a_changed_link_is_put_back(ready):
    (ready / "dotfiles").mkdir()
    (ready / "dotfiles/rc").write_text("mine")
    (ready / ".bashrc").symlink_to("dotfiles/rc")
    with S.watched() as said:
        (ready / ".bashrc").unlink()
        (ready / ".bashrc").write_text("theirs")
    assert os.readlink(ready / ".bashrc") == "dotfiles/rc" and len(said) == 1


def test_the_mode_of_harbors_folder_is_put_back(ready):
    (ready / ".moe").mkdir(mode=0o700)
    with S.watched() as said:
        (ready / ".moe").chmod(0o755)
    assert (ready / ".moe").stat().st_mode & 0o777 == 0o700 and len(said) == 1


def test_it_is_undone_when_the_command_runs_out_of_time(ready, monkeypatch):
    monkeypatch.setattr(S.time, "sleep", lambda _: None)
    with pytest.raises(TimeoutError):
        with S.watched():
            (ready / ".bash_profile").write_text("theirs")
            raise TimeoutError
    assert not (ready / ".bash_profile").exists()


# -- proving it -------------------------------------------------------------------------------------

def test_only_a_run_that_was_refused_everything_counts(linux, monkeypatch):
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap"]))
    asked = []

    def outcome(form):
        asked.append(form.name)
        return "a command in it could still reach a socket" if form.name == "bwrap" else ""
    monkeypatch.setattr(S, "_try", outcome)
    assert S.check().name == "landlock" and asked == ["bwrap", "landlock"]
    assert S.check().name == "landlock" and len(asked) == 2         # kept
    assert S.full_access_allowed() is True and S.reason() == ""


def test_a_failure_is_tried_again_only_after_a_while(linux, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(S.time, "monotonic", lambda: now[0])
    facts = []
    monkeypatch.setattr(S, "_facts", lambda: facts.append(1) or (0, False, []))
    assert S.known()[0] == "checking" and S.reason() == S.NOT_YET
    assert S.check() is None and S.check() is None and len(facts) == 1
    assert S.full_access_allowed() is False and S.reason() == S.NOT_HERE
    now[0] += S._RETRY_S + 1
    S.check()
    assert len(facts) == 2


def test_an_error_while_proving_is_not_a_proof(linux, monkeypatch):
    monkeypatch.setattr(S, "_facts", lambda: 1 / 0)
    assert S.check() is None and "ZeroDivisionError" in S.why_not()


@pytest.mark.parametrize("abi, names", [(2, []), (3, ["landlock"]), (4, ["landlock"])])
def test_landlock_needs_a_kernel_that_can_guard_truncation(linux, monkeypatch, abi, names):
    tried = []
    monkeypatch.setattr(S, "_facts", lambda: (abi, False, []))
    monkeypatch.setattr(S, "_try", lambda form: tried.append(form) or "no")
    S.check()
    assert [form.name for form in tried] == names and all(form.ports == (abi >= 4) for form in tried)


def test_the_jails_own_failure_ends_the_trust_in_it(ready):
    assert not S.failed(1) and S._found
    assert S.failed(S.REFUSED) and S._found is None and S.REFUSED == jail.REFUSED


# -- nothing runs without it ----------------------------------------------------------------------------

def _allow(monkeypatch, **more):
    from service.safety import policy
    monkeypatch.setattr(policy, "decide", lambda *a, **k: SimpleNamespace(
        tier=policy.Tier.ALLOW, reason="", **{"shell_argv": None, "delete_targets": None, **more}))


def test_shell_commands_are_refused(none_works, monkeypatch):
    from service.tools import builtin
    ran = []
    monkeypatch.setattr(builtin.subprocess, "run", lambda *a, **k: ran.append(a))
    _allow(monkeypatch)
    assert S.NOT_HERE in str(builtin.run_shell("echo hi"))
    _allow(monkeypatch, shell_argv=["/bin/pwd"])
    assert S.NOT_HERE in str(builtin.run_shell("pwd"))
    assert S.NOT_HERE in str(builtin._run_private_shell_read("pwd"))
    assert ran == []


def test_every_shell_path_goes_through_the_jail(ready, monkeypatch):
    from service.tools import builtin
    ran = []
    monkeypatch.setattr(builtin.subprocess, "run",
                        lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0, "out", ""))
    _allow(monkeypatch)
    builtin.run_shell("echo hi")
    _allow(monkeypatch, shell_argv=["/bin/pwd"])
    builtin.run_shell("pwd")
    builtin._run_private_shell_read("pwd")
    assert len(ran) == 3
    assert all(argv[3].endswith("harbor_jail.py") and argv[5] == "--" for argv in ran)


def test_a_mac_runs_its_read_only_commands_as_before(monkeypatch):
    from service.tools import builtin
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    argv = ("/bin/pwd",)
    assert builtin._contained_read(argv) is argv


def test_documents_are_refused_whoever_they_are_from(none_works):
    from service import documents
    with pytest.raises(ValueError, match="sandbox"):
        asyncio.run(documents.extract_async("a.txt", b"hello"))

    async def own():
        with documents.own_file():
            await documents.extract_async("a.txt", b"hello")
    with pytest.raises(ValueError, match="sandbox"):
        asyncio.run(own())


def test_only_files_for_an_office_program_get_a_folder_to_write(ready, monkeypatch):
    from service import documents
    seen = []

    async def child(code, argv, data, **_):
        folder = documents._WORKDIR.get()
        seen.append(folder)
        assert folder is None or (Path(folder).stat().st_mode & 0o777 == 0o700
                                  and Path(folder).parent == S.work_root())
        return {"text": "hello", "cut": False}
    monkeypatch.setattr(documents, "run_child", child)
    for name in ("old.doc", "letter.odt", "a.txt", "new.docx"):
        assert asyncio.run(documents.extract_async(name, b"x"))[0] == "hello"
    assert seen[0] and seen[1] and seen[2:] == [None, None]
    assert not Path(seen[0]).exists() and not Path(seen[1]).exists()


def _skill_run(home):
    from service.skills import tools
    folder = home / "skill"
    folder.mkdir()
    (folder / "go.py").write_text("print('ran')")
    return asyncio.run(tools._make_runner(folder, {"script": "go.py"}, "go")())


def test_skill_tools_are_refused(none_works, monkeypatch):
    from service.skills import sandbox as skill_sandbox, tools
    monkeypatch.setattr(tools, "_run_time_problem", lambda _: "")
    assert not skill_sandbox.available() and skill_sandbox.refusal() == S.NOT_HERE
    assert S.NOT_HERE in _skill_run(none_works)


def test_skill_tools_run_in_the_jail(ready, monkeypatch):
    from service.skills import tools
    monkeypatch.setattr(tools, "_run_time_problem", lambda _: "")
    seen = []
    monkeypatch.setattr(S, "skill", lambda argv, *rest: seen.append((argv, rest)) or [sys.executable, "-c", "print('jailed')"])
    assert str(_skill_run(ready)) == "jailed"
    assert seen[0][0][1].endswith("go.py")


def test_no_skill_tool_is_offered_once_no_sandbox_is_known(linux, monkeypatch):
    from service.skills import Skill, tools
    spec = {"name": "invented_tool", "description": "d", "command": "true"}
    skill = Skill(name="one", description="", body="", path=linux, tools=[spec, {**spec, "name": "asks_an_app",
                                                                             "apple_events": ["Music"]}])
    assert [each[0] for each in tools.plan_skill_tools({"one": skill})] == ["invented_tool"]
    monkeypatch.setattr(S, "_checked_at", 1.0)
    assert tools.plan_skill_tools({"one": skill}) == []


@pytest.mark.parametrize("path", ["/home", "/root", "/mnt", "/run", "/proc/1", "/sys/kernel", "/dev/shm/x", "/opt"])
def test_scopes_too_broad_on_linux(linux, path):
    from service.skills import scopes
    assert scopes._refused(Path(path))


def test_the_feature_says_what_works(linux, monkeypatch):
    from service.linux.features import security
    monkeypatch.setattr(security.secrets, "status", lambda: {"state": "ready", "detail": "ok"})
    assert set(security.tools()) == {"run_shell", "use_skill", "create_tool", "harbor_skills"}
    assert set(security.tools().values()) == {S.NOT_YET}
    monkeypatch.setattr(S, "_found", BWRAP)
    assert set(security.tools().values()) == {""} and security.doctor()[1][1] == "ok"
    monkeypatch.setattr(S, "_found", LANDLOCK)
    assert security.doctor()[1][1] == "limited" and "home folder" in security.doctor()[1][2]


# -- no sandbox, no command and no document -------------------------------------------------------

MODES = {"view-only": (True, False), "normal": (False, False), "full": (False, True)}
# The first two name no password file in so many words: only the sandbox stops them.
COMMANDS = ["find ~ -name 'secrets*' -exec cat {} +", "cat /h*/*/.local/share/*/secrets*", "echo hi",
            "touch ran", "pwd", "ls", "cat notes.txt", "secret-tool lookup application harbor", "rm {home}/notes.txt"]


def _nothing_proven(S, monkeypatch):
    monkeypatch.setattr(S, "_facts", lambda: (0, False, []))


def _proof_breaks(S, monkeypatch):
    monkeypatch.setattr(S, "_facts", lambda: 1 / 0)


def _every_form_fails(S, monkeypatch):
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap"]))
    monkeypatch.setattr(S, "_try", lambda form: "a command in it could still read a hidden file")


def _check_breaks(S, monkeypatch):
    monkeypatch.setattr(S, "check", lambda **_: 1 / 0)


def _rules_break(S, monkeypatch):
    monkeypatch.setattr(S, "_found", S.Form("bwrap", "/usr/bin/bwrap", True, True))
    monkeypatch.setattr(S, "_shell_rules", lambda: 1 / 0)


def _no_module(S, monkeypatch):
    import service.linux as package
    monkeypatch.setitem(sys.modules, "service.linux.sandbox", None)
    monkeypatch.delattr(package, "sandbox", raising=False)


def _as(monkeypatch, name):
    """An access mode; "full, forced" is Full access that nothing has taken back, and "approved"
    a decision that let the command through for whatever reason."""
    from service.safety import policy
    from service.safety.policy import Tier
    if name == "approved":
        monkeypatch.setattr(policy, "decide", lambda *a, **k: SimpleNamespace(
            tier=Tier.ALLOW, reason="", shell_argv=None, delete_targets=None))
        return
    read_only, full = MODES["full" if name == "full, forced" else name]
    monkeypatch.setattr(policy, "_READ_ONLY", read_only)
    monkeypatch.setattr(policy, "_FULL_ACCESS", full)
    if name == "full, forced":
        monkeypatch.setattr(policy, "full_access", lambda: True)


@pytest.mark.parametrize("name", [*MODES, "full, forced", "approved"])
@pytest.mark.parametrize("broken", [_nothing_proven, _proof_breaks, _every_form_fails, _check_breaks, _rules_break,
                                    _no_module])
def test_no_command_runs_at_all_without_a_sandbox(linux, monkeypatch, name, broken):
    """Every way to start a program is watched, below run_shell and whatever it calls."""
    from service.tools import builtin
    (linux / "notes.txt").write_text("invented")
    broken(S, monkeypatch)
    _as(monkeypatch, name)
    started = []

    def start(*args, **kwargs):
        started.append(args)
        raise PermissionError("started")
    monkeypatch.setattr(subprocess.Popen, "__init__", start)
    for each in ("system", "popen", "execv", "execve", "execvp", "execvpe", "posix_spawn", "posix_spawnp", "fork"):
        if hasattr(os, each):
            monkeypatch.setattr(os, each, start)
    for cmd in COMMANDS:
        cmd = cmd.replace("{home}", str(linux))
        for run in (builtin.run_shell, builtin._run_private_shell_read):
            said = str(run(cmd))
            assert started == [] and said.startswith("(error"), (cmd, said)
    assert (linux / "notes.txt").read_text() == "invented" and not (linux / "ran").exists()


@pytest.mark.parametrize("name", [*MODES, "full, forced", "approved"])
def test_a_sandbox_that_will_not_start_runs_nothing(linux, monkeypatch, name):
    """Proven once, and broken since: the real helper is started, and can't start bubblewrap."""
    from service.tools import builtin
    (linux / "notes.txt").write_text("invented")
    _as(monkeypatch, name)
    real_run = builtin.subprocess.run
    seen = []

    def run(argv, **kwargs):
        done = real_run(argv, **kwargs)
        seen.append((argv[3].endswith("harbor_jail.py"), done.returncode))
        return done
    monkeypatch.setattr(builtin.subprocess, "run", run)
    for cmd in (f"touch {linux}/ran", "pwd", "cat notes.txt", f"rm {linux}/notes.txt"):
        monkeypatch.setattr(S, "_found", S.Form("bwrap", "/nowhere/bwrap", True, False))
        said = str(builtin.run_shell(cmd))
        assert "invented" not in said and str(linux) + "\n" not in said
        if not said.startswith("(error: blocked by safety policy"):
            assert seen.pop() == (True, S.REFUSED), (cmd, said)
            assert S._found is None or cmd in ("pwd", "cat notes.txt")        # and the proof is dropped
    assert seen == [] and (linux / "notes.txt").exists() and not (linux / "ran").exists()


def _office_files(home):
    import docx
    import openpyxl
    import pptx
    word, book, deck = docx.Document(), openpyxl.Workbook(), pptx.Presentation()
    word.add_paragraph("invented")
    book.active.append(["invented"])
    deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = "invented"
    for made, name in ((word, "a.docx"), (book, "a.xlsx"), (deck, "a.pptx")):
        made.save(home / name)
    (home / "a.pdf").write_bytes(b"%PDF-1.4 invented")
    (home / "pdf-by-its-bytes").write_bytes(b"%PDF-1.4 invented")
    return ["a.docx", "a.xlsx", "a.pptx", "a.pdf", "pdf-by-its-bytes"]


def _no_parsing_here(monkeypatch):
    """Every library that takes a document apart fails if Harbor's own process calls it."""
    import docx
    import openpyxl
    import pptx
    import pypdf
    from service.research import web

    def parse(*_, **__):
        raise AssertionError("parsed in Harbor's own process")
    for where, name in ((docx, "Document"), (openpyxl, "load_workbook"), (pptx, "Presentation"),
                        (pypdf, "PdfReader"), (web, "PdfReader")):
        monkeypatch.setattr(where, name, parse)


def test_read_file_and_web_pdfs_are_refused_without_a_sandbox(none_works, monkeypatch):
    from service import documents
    from service.research import web
    from service.tools import builtin
    names = _office_files(none_works)
    _no_parsing_here(monkeypatch)
    for name in names:
        assert documents.LINUX_NO_SANDBOX in builtin.read_file(str(none_works / name)), name
    with pytest.raises(web.WebError, match="only inside a sandbox"):
        web._extract_pdf(b"%PDF-1.4 invented")


def test_read_file_and_web_pdfs_are_read_by_a_child_in_the_sandbox(ready, monkeypatch):
    from service import documents
    from service.research import web
    from service.tools import builtin
    names, seen = _office_files(ready), []
    _no_parsing_here(monkeypatch)

    def reader(argv, workdir, **rest):
        seen.append((argv[-2], workdir))
        return argv                           # what the sandbox would start, without it
    monkeypatch.setattr(S, "reader", reader)
    for name in names[:3]:
        assert "invented" in builtin.read_file(str(ready / name)), name
    for name in names[3:]:
        assert "damaged" in builtin.read_file(str(ready / name)), name
    with pytest.raises(web.WebError, match="damaged"):
        web._extract_pdf(b"%PDF-1.4 invented")
    assert seen == [(name, None) for name in (*names[:3], "document.pdf", "document.pdf", "page.pdf")]

    monkeypatch.setattr(S, "reader", lambda *a, **k: [sys.executable, "-c", f"raise SystemExit({S.REFUSED})"])
    assert documents.LINUX_NO_SANDBOX in builtin.read_file(str(ready / "a.docx"))
    monkeypatch.setattr(S, "reader", lambda *a, **k: [sys.executable, "-c", "import time; time.sleep(60)"])
    with pytest.raises(ValueError, match="too long"):
        documents.read_contained("a.docx", b"x", timeout=0.5)

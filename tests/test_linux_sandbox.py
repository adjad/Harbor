"""The Linux command sandbox: its rules, and that nothing runs without it.

What the kernel does with the rules is checked on a real Ubuntu by
linux/jail/jail_live_check.py (linux-security.yml). Here the system-call filter is run
through a small interpreter, and the command lines are read.
"""
from __future__ import annotations

import asyncio
import contextlib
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

LATER: list[float] = []                 # when check() would have been called again
REAL_CHECK_LATER = S._check_later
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
    monkeypatch.setattr(S, "_failures", 0)
    monkeypatch.setattr(S, "_check_later", lambda seconds: LATER.append(seconds))
    LATER.clear()
    return home


@pytest.fixture
def ready(linux, monkeypatch):
    monkeypatch.setattr(S, "_found", BWRAP)
    return linux


@pytest.fixture
def none_works(linux, monkeypatch):
    monkeypatch.setattr(S, "check", lambda **_: None)
    return linux


def policy_of(command):
    """What the helper will read, by the helper's own reading of it."""
    order = os.pread(command.order.fileno(), 1 << 20, 0)
    return json.loads(order)["policy"], json.loads(order)["argv"]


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
    return {**policy_of(S._command(BWRAP, ["/bin/true"], cwd="/"))[0], **changes}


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
    # cgroup.kill is in there: a command could end the person's other apps.
    system = argv.index("/sys")
    assert system > opened and argv[system - 1:system + 2] == ["--ro-bind", "/sys", "/sys"]
    cover = argv.index("--tmpfs", argv.index(str(frozen)))
    assert argv[cover - 2:cover + 4] == ["--perms", "0000", "--tmpfs", str(hidden), "--remount-ro", str(hidden)]
    assert argv.index(str(frozen)) > argv.index(str(tmp_path / "up"))     # the folder above is pinned first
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
    monkeypatch.setattr(S, "_shell_rules", lambda **how: rules)
    real = S._command
    monkeypatch.setattr(S, "_command", lambda form, argv, **given: asked.append(given) or real(form, argv, **given))
    monkeypatch.setattr(S, "_run_child", lambda argv, **k: subprocess.CompletedProcess(argv, 1, "", "no"))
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


def test_a_speech_worker_reads_its_model_and_nothing_else_and_has_no_time_limit(ready):
    """For voice's speech models (service/linux/voice/engine.py): a meeting is heard for hours."""
    from service.paths import MOE_DIR
    model = Path(MOE_DIR) / "models" / "invented-speech"
    model.mkdir(parents=True)
    (model.parent / "link").symlink_to(model)
    command = S.speech(["/bin/true"], read=[model, model.parent / "link"])
    policy, argv = policy_of(command)
    assert argv == ["/bin/true"]
    assert (policy["view"], policy["net"], policy["ports"]) == ("empty", "none", [])
    assert (policy["write"], policy["work"], policy["read"], policy["cwd"]) == ([], [], [], "/")
    assert policy["cpu"] == 0 and 512 <= policy["memory"] <= 4096 and policy["tasks"] == 64
    assert policy["give"] == [*S._runtime(), str(model.resolve()), str(model.resolve())]
    assert not any(Path(path) in (ready, Path(MOE_DIR), Path("/")) for path in policy["give"])


def test_a_speech_worker_is_never_run_without_a_sandbox(none_works):
    with pytest.raises(S.Unavailable):
        S.speech(["/bin/true"], read=[])


@pytest.mark.parametrize("where", [
    "/", "~", "~/.moe", "~/.local/share", "~/.local/share/harbor", "~/.local/share/keyrings/x", "~/.ssh",
    "~/.ssh/keys", "~/.config/gh", "relative/models", "~/link-to-ssh", "~/link-to-home"])
def test_a_speech_worker_is_never_shown_passwords_or_keys(ready, where):
    from service.paths import MOE_DIR
    Path(MOE_DIR).mkdir(parents=True, exist_ok=True)
    (ready / ".ssh").mkdir(exist_ok=True)
    (ready / "link-to-ssh").symlink_to(ready / ".ssh")
    (ready / "link-to-home").symlink_to(ready)
    path = where.replace("~", str(ready), 1) if where.startswith("~") else where
    with pytest.raises(ValueError):
        S.speech(["/bin/true"], read=[path])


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


def test_data_and_keyrings_are_never_moved(ready):
    """Something else can make them while a command runs: gone, saved passwords look lost."""
    store, ring = ready / ".local/share/harbor/secrets.v1", ready / ".local/share/keyrings/login.keyring"
    work = ready / ".cache/harbor/work"
    with S.watched() as said:
        for path in (store, ring):
            path.parent.mkdir(parents=True)
            path.write_text("invented")
        work.mkdir(parents=True)
    assert said == [] and store.read_text() == ring.read_text() == "invented" and work.is_dir()
    assert not list(ready.rglob("*set-aside*"))


def test_a_folder_that_holds_the_keyring_is_left_where_it_is(ready):
    """~/.local was a link and is a folder now: what is in it may be the only copy."""
    (ready / "disk/local").mkdir(parents=True)
    (ready / ".local").symlink_to("disk/local")
    with S.watched() as said:
        (ready / ".local").unlink()
        (ready / ".local/share/keyrings").mkdir(parents=True)
        (ready / ".local/share/keyrings/login.keyring").write_text("invented")
    assert (ready / ".local/share/keyrings/login.keyring").read_text() == "invented"
    assert not list(ready.glob(".local.*")) and len(said) == 1 and "left it as it is" in said[0]


def test_what_is_said_does_not_blame_the_command(ready):
    with S.watched() as said:
        (ready / ".bash_profile").write_text("x")
    assert "while the command ran" in said[0] and "command made" not in said[0] and "by the command" not in said[0]


def test_harbors_own_folders_are_there_and_hidden_before_a_command(ready, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(ready / "data"))
    policy, _ = policy_of(S.shell(["true"]))
    for name in (".moe", "data/harbor", ".config/harbor", ".local/state/harbor", ".cache/harbor"):
        assert (ready / name).is_dir() and (ready / name).stat().st_mode & 0o777 == 0o700, name
        assert str(ready / name) in policy["hide"], name
    # Nobody but the desktop makes a keyring folder, and a command may not see one that is there.
    assert not (ready / "data/keyrings").exists() and str(ready / "data/keyrings") in policy["hide"]


def test_every_file_that_runs_later_or_lets_somebody_in_is_frozen(ready, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(ready / "conf"))
    monkeypatch.setenv("XDG_DATA_HOME", str(ready / "data"))
    frozen = policy_of(S.shell(["true"]))[0]["freeze"]
    for name in (".bash_aliases", ".ssh/authorized_keys", ".ssh/rc", ".ssh/environment", "conf/autostart",
                 "conf/systemd/user", "conf/environment.d", "data/systemd/user", "data/applications",
                 ".config/autostart", ".config/systemd/user"):
        assert str(ready / name) in frozen, name
    with S.watched() as said:
        for name in ("conf/autostart/a.desktop", ".ssh/authorized_keys"):
            (ready / name).parent.mkdir(parents=True)
            (ready / name).write_text("x")
    assert len(said) == 2 and not (ready / "conf/autostart").exists() and not (ready / ".ssh/authorized_keys").exists()


def test_files_made_unreadable_in_harbors_folder_are_put_back(ready, monkeypatch):
    """Landlock has no rule for modes, so chmod works there."""
    monkeypatch.setattr(S, "_found", LANDLOCK)
    deep = ready / ".moe/one/two"
    deep.mkdir(parents=True, mode=0o700)
    (deep / "facts.db").write_text("x")
    (deep / "facts.db").chmod(0o600)
    (deep / "stricter").write_text("x")
    (deep / "stricter").chmod(0o644)
    with S.watched() as said:
        (deep / "facts.db").chmod(0)
        (deep / "stricter").chmod(0o600)            # Harbor itself, meanwhile
        (deep.parent).chmod(0)
    assert (deep / "facts.db").stat().st_mode & 0o777 == 0o600
    assert (deep / "stricter").stat().st_mode & 0o777 == 0o600
    assert deep.parent.stat().st_mode & 0o700 == 0o700 and len(said) == 1 and " 2 " in said[0]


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
    monkeypatch.setattr(S, "_facts", lambda: (4, False, ["/usr/bin/bwrap"]))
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


def test_harbor_itself_checks_again_until_a_sandbox_works(linux, monkeypatch):
    """Without one, commands are off the list, so no command would ever ask for a check."""
    answers = [(0, False, [])] * 12
    monkeypatch.setattr(S, "_RETRY_S", 0.01)
    monkeypatch.setattr(S, "_RETRY_AT_MOST_S", 0.05)
    monkeypatch.setattr(S, "_facts", lambda: answers.pop() if answers else (4, False, []))
    monkeypatch.setattr(S, "_try", lambda form: "")
    waits, real = [], REAL_CHECK_LATER
    monkeypatch.setattr(S, "_check_later", lambda seconds: waits.append(seconds) or real(seconds))
    assert S.check() is None
    until = S.time.monotonic() + 20
    while not S._found and S.time.monotonic() < until:
        S.time.sleep(0.01)
    assert S._found and S._found.name == "landlock" and S._failures == 0
    assert len(waits) == 12 and waits[:3] == [0.02, 0.04, 0.05] and max(waits) == 0.05
    S._timer.join(5)
    assert S._timer.daemon and len(waits) == 12                 # and then it stops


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


def test_systemds_part_is_left_out_where_it_does_not_work(linux, monkeypatch):
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap"]))
    monkeypatch.setattr(S, "_try", lambda form: "it could not say that a command had started" if form.scope else "")
    assert S.check() == S.Form("bwrap", "/usr/bin/bwrap", True, False)


# -- handing a command over, and what the helper says -------------------------------------------------

MARK = "marked-by-the-test"


def test_no_part_of_a_command_is_on_a_command_line(ready, monkeypatch):
    """systemd-run from v258 expands ${NAME} and $$ in its command line, and any version writes
    that line to the journal."""
    text = f'd={MARK}; echo "${{d}}" $$ %h'
    command = S.shell(["/bin/sh", "-c", text])
    assert policy_of(command)[1] == ["/bin/sh", "-c", text]
    assert list(command) == [sys.executable, "-I", "-S", str(S._jail_file()), "--start",
                             str(command.order.fileno()), str(command.report.fileno())]

    plain, odd = good(scope=True), good(scope=True, cwd=f"/${{HOME}}/{MARK}", python=f"/opt/${{d}} {MARK}/python")
    assert jail.scope_argv(plain, 9) == jail.scope_argv(odd, 9)
    line = jail.scope_argv(plain, 9)
    assert not any("$" in each or "%" in each for each in line) and line[-3:] == ["--", "/bin/sh", "/proc/self/fd/9"]
    assert any(each.startswith("--description=") for each in line)

    # The next step is in an open file, quoted: a folder named $(x) is only a name there.
    made, ran = [], []

    def memfd(*_):
        made.append(os.open(ready / "next", os.O_RDWR | os.O_CREAT, 0o600))
        return made[0]
    monkeypatch.setattr(os, "memfd_create", memfd, raising=False)
    monkeypatch.setattr(os, "execv", lambda path, argv: ran.append(argv))
    jail._into_a_scope(odd, [odd["python"], "-I", "-S", "/srv/$(touch x)/harbor_jail.py"])
    os.close(made[0])
    assert ran == [jail.scope_argv(odd, made[0])]
    assert (ready / "next").read_text() == (f"exec '/opt/${{d}} {MARK}/python' -I -S '/srv/$(touch x)/harbor_jail.py' "
                                            "--in-scope\n")


def test_the_helper_reads_what_it_was_handed(ready, monkeypatch):
    command = S.shell(["/bin/sh", "-c", "echo é; true"])
    monkeypatch.setattr(jail, "ORDER", command.order.fileno())
    if not hasattr(os, "memfd_create"):         # a Mac: nothing is sealed here
        monkeypatch.setattr(jail, "_sealed", lambda number: True)
    policy, argv = jail._order()
    assert argv == ["/bin/sh", "-c", "echo é; true"] and policy == policy_of(command)[0]
    monkeypatch.setattr(jail, "_sealed", lambda number: True)
    for wrong in ("", "[]", "{}", '{"policy": {}, "argv": ["x"]}', json.dumps({"policy": good(), "argv": []}),
                  json.dumps({"policy": good(), "argv": "x"}), json.dumps({"policy": good(), "argv": ["a\0b"]})):
        (ready / "order").write_text(wrong)
        with open(ready / "order") as given, pytest.raises(jail.Refused):
            monkeypatch.setattr(jail, "ORDER", given.fileno())
            jail._order()


def _helper(monkeypatch, home, does):
    """A stand-in for the helper's file. `started` in it is the helper's word."""
    made = home / "harbor_jail.py"
    made.write_text("import os, sys, time\nreport = int(sys.argv[3])\n"
                    "started = lambda: os.write(report, b'started\\n')\n" + does)
    monkeypatch.setattr(S, "_jail_file", lambda: made)


FORGED = "print('harbor-jail: no', file=sys.stderr, flush=True); sys.exit(125)"


def test_a_command_cannot_pretend_that_it_did_not_run(ready, monkeypatch):
    """The exit code and the text are the command's own. The helper's word is not."""
    from service.tools import builtin
    _allow(monkeypatch)
    _helper(monkeypatch, ready, "started(); " + FORGED)
    for argv in (None, ["/bin/pwd"]):
        _allow(monkeypatch, shell_argv=argv)
        said = str(builtin.run_shell("x"))
        assert "harbor-jail: no" in said and S.FAILED not in said and S.UNSURE not in said and S._found
    monkeypatch.setattr("service.skills.tools._run_time_problem", lambda _: "")
    said = _skill_run(ready)
    assert "harbor-jail: no" in said and "not run" not in said and S._found


@pytest.mark.parametrize("sealed, sentence", [(True, S.FAILED), (False, S.UNSURE)])
@pytest.mark.parametrize("does", [FORGED, "sys.exit(1)", "os.kill(os.getpid(), 9)", "sys.exit(0)"])
def test_without_the_helpers_word_harbor_says_what_it_knows(ready, monkeypatch, sealed, sentence, does):
    """However bubblewrap or systemd-run ended: "nothing was run" only with proof, and the
    sandbox is proven again before the next command."""
    from service.tools import builtin
    _helper(monkeypatch, ready, does)
    # Only the report's seal at the end: an order that can't be sealed is never handed over.
    real_seal, real_private, handing = S._seal, S.private_file, []

    def private(name, data=b""):
        handing.append(1)
        try:
            return real_private(name, data)
        finally:
            handing.pop()
    monkeypatch.setattr(S, "private_file", private)
    monkeypatch.setattr(S, "_seal", lambda number: real_seal(number) if handing else sealed)
    _allow(monkeypatch)
    for run in (lambda: str(builtin.run_shell("x")), lambda: str(builtin._run_private_shell_read("pwd"))):
        monkeypatch.setattr(S, "_found", BWRAP)
        said = run()
        assert LATER == [0] and (LATER.clear() is None)          # and Harbor checks at once
        assert sentence in said and {S.FAILED, S.UNSURE} - {sentence} == {
            each for each in (S.FAILED, S.UNSURE) if each not in said}, said
        assert S._found is None and S.known()[0] == "checking"
    monkeypatch.setattr(S, "_found", BWRAP)
    monkeypatch.setattr("service.skills.tools._run_time_problem", lambda _: "")
    said = _skill_run(ready)
    assert sentence in said and ("not run" in said) is sealed and S._found is None


@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="memfd and its seals are Linux's")
def test_a_helper_that_comes_too_late_can_not_start_anything(ready):
    """Once Harbor has said that nothing was run, nothing is."""
    command = S.shell(["true"])
    assert command.outcome() == "refused"
    with pytest.raises(OSError):
        os.write(command.report.fileno(), b"started\n")
    command = S.shell(["true"])
    os.write(command.report.fileno(), b"started\n")
    assert command.outcome() == "started" and S.settle(command) == "" and S._found


def test_what_was_undone_is_said_after_a_timeout_too(ready, monkeypatch):
    from service.tools import builtin
    _allow(monkeypatch)

    def run(*_, **__):
        (ready / ".bash_profile").write_text("x")
        raise subprocess.TimeoutExpired("x", 120)
    monkeypatch.setattr(builtin.subprocess, "run", run)
    said = str(builtin.run_shell("x"))
    assert "timed out" in said and ".bash_profile" in said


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

    def run(argv, pass_fds=(), **_):
        assert pass_fds == (argv.order.fileno(), argv.report.fileno())
        ran.append(argv)
        os.write(pass_fds[1], b"started\n")
        return subprocess.CompletedProcess(argv, 0, "out", "")
    monkeypatch.setattr(builtin.subprocess, "run", run)
    _allow(monkeypatch)
    builtin.run_shell("echo hi")
    _allow(monkeypatch, shell_argv=["/bin/pwd"])
    builtin.run_shell("pwd")
    builtin._run_private_shell_read("pwd")
    assert len(ran) == 3
    assert all(argv[3].endswith("harbor_jail.py") and argv[4] == "--start" for argv in ran)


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


def test_a_reader_works_inside_harbor_s_own_folder(ready, monkeypatch, tmp_path):
    """When the vault is on, that is the only folder encrypted: pictures and sound cut from a
    private document must not wait for the reader in ~/.cache."""
    from service import paths
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path / "moe")
    root = S.work_root()
    assert root == tmp_path / "moe" / "reader-work" and root.stat().st_mode & 0o777 == 0o700
    assert any(root.is_relative_to(hidden) for hidden in S.data_roots())     # no command sees it



def test_what_readers_left_behind_goes_at_the_start_and_nothing_else(linux, monkeypatch, tmp_path):
    from service import paths
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path / "moe")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    old = tmp_path / "cache" / "harbor" / "work" / "harbor-document-x"
    old.mkdir(parents=True)
    (old / "page-1.png").write_text("invented")
    (tmp_path / "cache" / "harbor" / "other").mkdir()
    left = S.work_root() / "harbor-document-y"
    left.mkdir()
    (left / "sound.wav").write_text("invented")
    elsewhere = tmp_path / "theirs"
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("invented")
    (S.work_root() / "a link").symlink_to(elsewhere)
    S.forget_old_work()
    assert not (tmp_path / "cache" / "harbor" / "work").exists() and (tmp_path / "cache" / "harbor" / "other").exists()
    assert list(S.work_root().iterdir()) == [] and (elsewhere / "keep").exists()
    S.forget_old_work()                                 # nothing there is no error
    (tmp_path / "cache" / "harbor" / "work").symlink_to(elsewhere)
    S.forget_old_work()
    assert not (tmp_path / "cache" / "harbor" / "work").is_symlink() and (elsewhere / "keep").exists()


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
    assert tools.plan_skill_tools({"one": skill}) == [] and tools.held_back       # still checking
    monkeypatch.setattr(S, "_found", BWRAP)
    assert [each[0] for each in tools.plan_skill_tools({"one": skill})] == ["invented_tool"]
    assert not tools.held_back
    monkeypatch.setattr(S, "_found", None)
    monkeypatch.setattr(S, "_checked_at", 1.0)
    assert tools.plan_skill_tools({"one": skill}) == []


def test_skills_held_back_are_read_again_once_the_sandbox_is_proven(linux, monkeypatch):
    from service.linux import capabilities
    from service.linux.features import security
    from service.skills import tools
    started = []
    monkeypatch.setattr(capabilities, "background", lambda work, name: (work.close(), started.append(name)))
    monkeypatch.setattr(S, "on_ready", [])
    monkeypatch.setattr(S, "_facts", lambda: (0, False, []))

    async def scenario():
        security.start(None)
        monkeypatch.setattr(tools, "held_back", True)
        monkeypatch.setattr(S, "_try", lambda form: "")
        monkeypatch.setattr(S, "_facts", lambda: (6, True, []))
        await asyncio.to_thread(S.check)                    # proven, on another thread
        await asyncio.sleep(0)
    asyncio.run(scenario())
    assert started == ["old reader folders", "sandbox check", "skills after the sandbox"]
    monkeypatch.setattr(tools, "held_back", False)
    monkeypatch.setattr(S, "_found", None)
    S.check()
    assert started == ["old reader folders", "sandbox check", "skills after the sandbox"]       # nothing was held back


def test_full_access_never_waits_for_the_sandbox_to_be_proven(linux, monkeypatch):
    """It is asked on the event loop (GET /mode, a decision): the background check proves it."""
    from service.safety import policy
    asked = []
    monkeypatch.setattr(S, "check", lambda **k: asked.append(k))
    monkeypatch.setattr(S, "_try", lambda form: asked.append(form) or "")
    assert policy.full_access_offer() == (False, policy._NOT_YET_FULL_ACCESS)
    monkeypatch.setattr(S, "_checked_at", 1.0)
    assert policy.full_access_offer() == (False, policy._NO_FULL_ACCESS)
    monkeypatch.setattr(S, "_found", BWRAP)
    assert policy.full_access_offer() == (True, "") and asked == []


def test_the_card_for_a_new_tool_says_what_it_can_reach_here(linux, monkeypatch):
    from service.skills import scopes
    monkeypatch.setattr(S, "_found", BWRAP)                          # the internet only with port rules
    for given in (([], []), ([linux / "In"], [])):
        said = scopes.describe(*given)
        assert "on this computer" in said and "53, 80 or 443" in said and "nothing else" not in said
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert scopes.describe([], []) == "Sandboxed: cannot read or write any of your files."
    assert scopes.describe([linux / "In"], []).endswith(" — nothing else.")


def test_a_document_is_never_written_to_disk(ready, monkeypatch):
    """Its text would stay in free disk space, outside an encrypted folder."""
    from service import documents
    _helper(monkeypatch, ready, "import json; order = json.loads(os.pread(int(sys.argv[2]), 1 << 20, 0))\n"
            "started(); os.execv(order['argv'][0], order['argv'])")
    monkeypatch.setattr(S, "reader", lambda argv, *a, **k: S._command(
        BWRAP, [sys.executable, "-c", "import json, sys; print(json.dumps({'text': sys.stdin.read()}))"], cwd="/"))
    held, real = [], S.private_file

    def watched(name, data=b""):
        held.append((name, data))
        return real(name, data)
    monkeypatch.setattr(S, "private_file", watched)
    for each in ("TemporaryFile", "NamedTemporaryFile", "mkstemp", "SpooledTemporaryFile"):
        if hasattr(os, "memfd_create") or each != "TemporaryFile":
            monkeypatch.setattr(documents.tempfile, each, lambda *a, **k: 1 / 0)
    assert documents.read_contained("a.txt", "invented é".encode())[0] == "invented é"
    assert ("harbor-document", "invented é".encode()) in held


@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="memfd and its seals are Linux's")
def test_what_is_handed_over_is_in_memory_and_can_not_be_changed():
    with S.private_file("x", b"invented") as given:
        assert os.readlink(f"/proc/self/fd/{given.fileno()}").startswith("/memfd:x")
        assert given.read() == b"invented"
        with pytest.raises(OSError):
            os.pwrite(given.fileno(), b"other", 0)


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
    assert security.tools() == {"run_shell": "", "use_skill": "", "harbor_skills": "", "create_tool": ""}
    assert security.doctor()[1][1] == "ok"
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
    monkeypatch.setattr(S, "_shell_rules", lambda **how: 1 / 0)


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
            assert (S.FAILED if hasattr(os, "memfd_create") else S.UNSURE) in said, (cmd, said)
            assert S._found is None                                           # and the proof is dropped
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
        return jailed(argv)                   # what the sandbox would start, without it
    _helper(monkeypatch, ready, "import json; order = json.loads(os.pread(int(sys.argv[2]), 1 << 20, 0))\n"
            "started(); os.execv(order['argv'][0], order['argv'])")

    def jailed(argv):
        return S._command(BWRAP, argv, cwd="/")
    monkeypatch.setattr(S, "reader", reader)
    for name in names[:3]:
        assert "invented" in builtin.read_file(str(ready / name)), name
    for name in names[3:]:
        assert "damaged" in builtin.read_file(str(ready / name)), name
    with pytest.raises(web.WebError, match="damaged"):
        web._extract_pdf(b"%PDF-1.4 invented")
    assert seen == [(name, None) for name in (*names[:3], "document.pdf", "document.pdf", "page.pdf")]

    monkeypatch.setattr(S, "reader", lambda *a, **k: jailed([sys.executable, "-c", "import time; time.sleep(60)"]))
    with pytest.raises(ValueError, match="too long"):
        documents.read_contained("a.docx", b"x", timeout=1.5)

    # A reader that has been taken over can't fill Harbor's memory.
    endless = "import sys\nwhile True: sys.stdout.write('x' * 65536)"
    monkeypatch.setattr(S, "reader", lambda *a, **k: jailed([sys.executable, "-c", endless]))
    with pytest.raises(ValueError, match="too large or complex"):
        documents.read_contained("a.docx", b"x", timeout=20)
    monkeypatch.setattr(documents, "_CHILD_MEDIA_BYTES", 1 << 20)
    with pytest.raises(ValueError, match="too large or complex"):
        asyncio.run(documents.run_child("x", [], b"x", timeout=20))

    _helper(monkeypatch, ready, "sys.exit(1)")
    assert documents.LINUX_NO_SANDBOX in builtin.read_file(str(ready / "a.docx"))
    with pytest.raises(ValueError, match="only inside a sandbox"):
        asyncio.run(documents.run_child("x", [], b"x", timeout=20))


# -- an interpreter built without the seal numbers (issue 165) ------------------------------------------
# The packaged Python's fcntl has no F_ADD_SEALS, F_GET_SEALS or F_SEAL_*. Every kernel Harbor runs
# on has them, so Harbor uses Linux's own numbers (include/uapi/linux/fcntl.h) when Python lacks them.

_KERNEL = {"F_ADD_SEALS": 1024 + 9, "F_GET_SEALS": 1024 + 10, "F_SEAL_SEAL": 0x1, "F_SEAL_SHRINK": 0x2,
           "F_SEAL_GROW": 0x4, "F_SEAL_WRITE": 0x8}


def _without_seal_numbers(monkeypatch, path: Path, name: str, platform: str = "linux"):
    """A fresh copy of `path`, loaded with an fcntl and an os that have no seal or memfd numbers.
    Calls still reach the real fcntl.fcntl."""
    import fcntl as real
    calls = []

    def fcntl_call(number, command, argument=0):
        calls.append((command, argument))
        return real.fcntl(number, command, argument)
    bare = SimpleNamespace(fcntl=fcntl_call, **{key: getattr(real, key) for key in dir(real)
                                                if not key.startswith(("F_ADD_SEALS", "F_GET_SEALS", "F_SEAL_", "_"))
                                                and key != "fcntl"})
    assert not hasattr(bare, "F_ADD_SEALS") and not hasattr(bare, "F_SEAL_WRITE")
    os_bare = SimpleNamespace(**{key: getattr(os, key) for key in dir(os)
                                 if not key.startswith(("MFD_", "_"))})
    monkeypatch.setitem(sys.modules, "fcntl", bare)
    monkeypatch.setattr(sys, "platform", platform)
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)      # its dataclasses look themselves up
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, "fcntl", real)
    monkeypatch.setattr(module, "os", os_bare, raising=False)
    return module, calls


def test_without_python_s_seal_numbers_the_kernel_s_own_are_used(monkeypatch):
    copy, calls = _without_seal_numbers(monkeypatch, ROOT / "service/linux/sandbox.py", "sandbox_bare")
    assert {key: getattr(copy, key) for key in _KERNEL} == _KERNEL
    assert (copy.MFD_CLOEXEC, copy.MFD_ALLOW_SEALING) == (0x1, 0x2)       # include/uapi/linux/memfd.h
    helper, _ = _without_seal_numbers(monkeypatch, ROOT / "linux/jail/harbor_jail.py", "jail_bare")
    assert helper.F_ADD_SEALS == _KERNEL["F_ADD_SEALS"] and helper.SEALED == 0xF


def test_where_python_has_the_seal_numbers_they_are_the_kernel_s():
    import fcntl
    known = {key: getattr(fcntl, key) for key in _KERNEL if hasattr(fcntl, key)}
    assert known == {key: _KERNEL[key] for key in known}


def test_off_linux_nothing_is_sealed_with_linux_s_numbers(monkeypatch):
    copy, calls = _without_seal_numbers(monkeypatch, ROOT / "service/linux/sandbox.py", "sandbox_mac", "darwin")
    assert copy.F_ADD_SEALS is None
    with copy.private_file("x") as made:
        assert copy._seal(made.fileno()) is False and calls == []


@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="memfd and its seals are Linux's")
def test_without_python_s_seal_numbers_a_hand_off_is_still_sealed(monkeypatch):
    """What the packaged interpreter does on a real kernel: it seals with Linux's numbers."""
    copy, calls = _without_seal_numbers(monkeypatch, ROOT / "service/linux/sandbox.py", "sandbox_sealing")
    order = copy.private_file("harbor-order", b"{}")
    assert (1033, 0xF) in calls and copy._seal(order.fileno()) is True
    with pytest.raises(OSError):
        os.write(order.fileno(), b"x")
    report = copy.private_file("harbor-report")
    helper, _ = _without_seal_numbers(monkeypatch, ROOT / "linux/jail/harbor_jail.py", "jail_sealing")
    monkeypatch.setattr(helper, "REPORT", os.dup(report.fileno()), raising=False)
    helper._say_started()
    with pytest.raises(OSError):
        os.write(report.fileno(), b"x")
    assert os.pread(report.fileno(), 64, 0) == b"started\n"


# -- `harbor doctor`'s own process ----------------------------------------------------------------------

@pytest.fixture
def told(linux, monkeypatch):
    said = []
    monkeypatch.setattr(S, "_announce", lambda: said.append(1))
    return said


def test_doctor_s_process_looks_at_the_sandbox_and_the_row_resolves(linux, told, monkeypatch):
    from service.linux.features import security
    monkeypatch.setattr(security.secrets, "quick_status", lambda: {"state": "ready", "detail": "ok"})
    monkeypatch.setattr(S, "_try", lambda form: "")
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap"]))
    assert security.doctor()[1][2] == S.NOT_YET
    listened = []
    monkeypatch.setattr(S, "on_ready", [lambda: listened.append(1)])
    security.probe()
    assert S.known()[0] == "ready" and security.doctor()[1][2] != S.NOT_YET
    assert told == [] and LATER == [] and listened == []    # nobody told, nothing planned


def test_doctor_s_look_makes_none_of_harbor_s_folders(linux, told, monkeypatch, tmp_path):
    """`harbor doctor` only looks: the real trial runs, and nothing of Harbor's is made."""
    import tempfile
    from service.linux.features import security
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap"]))
    monkeypatch.setattr(S, "_run_child", lambda argv, **k: subprocess.CompletedProcess(argv, 1, "", "no"))
    listening = MagicMock()
    listening.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 9)
    monkeypatch.setattr(S.socket, "socket", lambda *a: listening)
    before = sorted(str(path) for path in linux.rglob("*"))
    security.probe()
    assert S.known()[0] == "missing" and sorted(str(path) for path in linux.rglob("*")) == before
    assert not (linux / ".moe").exists() and list((tmp_path / "tmp").iterdir()) == []


def test_doctor_s_look_plans_nothing_when_no_sandbox_works(linux, told, monkeypatch):
    from service.linux.features import security
    monkeypatch.setattr(S, "_try", lambda form: "no")
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap"]))
    security.probe()
    assert S.known()[0] == "missing" and told == [] and LATER == []


def test_doctor_s_look_at_the_sandbox_has_a_time_limit(linux, told, monkeypatch):
    import time
    from service.linux.features import security
    tried = []
    monkeypatch.setattr(S, "_facts", lambda: (4, True, ["/usr/bin/bwrap", "/usr/local/bin/bwrap"]))
    monkeypatch.setattr(S, "_try", lambda form: tried.append(form) or time.sleep(0.3) or "slow")
    started = time.monotonic()
    security.probe(limit=0.2)
    assert time.monotonic() - started < 1 and len(tried) == 1
    assert S.known()[0] == "checking" and told == [] and LATER == [] and S._until is None


def test_a_trial_cut_short_leaves_no_process_behind(tmp_path, monkeypatch):
    import time
    try:
        runs = subprocess.run(["/bin/sleep", "0"], capture_output=True, timeout=5).returncode == 0
    except OSError:
        runs = False
    if not runs:
        pytest.skip("the sandbox does not allow running sleep")
    pid = tmp_path / "pid"
    monkeypatch.setattr(S, "_until", time.monotonic() + 0.5)
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        S._run_child(["/bin/sh", "-c", f"sleep 30 & echo $! > {pid}; wait"])
    assert time.monotonic() - started < 5        # nothing it started kept it waiting
    left = int(pid.read_text())
    for _ in range(50):
        try:
            os.kill(left, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the trial's own child outlived it")


def test_a_trial_cut_short_is_not_held_by_a_process_outside_its_group(tmp_path, monkeypatch):
    """Something in another session that keeps the trial's output open can't make the check wait."""
    import signal
    import time
    pid = tmp_path / "pid"
    outside = ("import subprocess, sys, time; "
               "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], start_new_session=True); "
               f"open({str(pid)!r}, 'w').write(str(p.pid)); time.sleep(30)")
    monkeypatch.setattr(S, "_until", time.monotonic() + 1.5)
    monkeypatch.setattr(S, "_REAP_S", 0.3)
    started = time.monotonic()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            S._run_child([sys.executable, "-c", outside])
        assert time.monotonic() - started < 5        # the output still open didn't keep it waiting
    finally:
        if pid.exists():
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(pid.read_text()), signal.SIGKILL)


def test_a_trial_cut_short_leaves_no_folder_behind(ready, tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    (tmp_path / "tmp").mkdir()

    def late(argv, **given):
        raise subprocess.TimeoutExpired(argv, 0.1)
    monkeypatch.setattr(S, "_run_child", late)
    listening = MagicMock()
    listening.__enter__.return_value.getsockname.return_value = ("127.0.0.1", 9)
    monkeypatch.setattr(S.socket, "socket", lambda *a: listening)
    assert S._try(BWRAP) == "TimeoutExpired" and list((tmp_path / "tmp").iterdir()) == []


def test_doctor_looks_only_where_there_is_something_to_learn(linux, monkeypatch):
    from service.linux.features import security
    looked = []
    monkeypatch.setattr(S, "check", lambda **k: looked.append(1))
    monkeypatch.setattr(S, "_found", BWRAP)
    security.probe()
    monkeypatch.setattr(S, "_found", None)
    monkeypatch.setattr(S, "_checked_at", 1.0)
    security.probe()
    monkeypatch.setattr(S, "_checked_at", None)
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    security.probe()
    assert looked == []


# -- nothing is handed over that could still be changed -------------------------------------------------

def test_an_order_that_can_not_be_sealed_is_not_handed_over(ready, monkeypatch):
    monkeypatch.setattr(S, "F_ADD_SEALS", 1024 + 9)         # as on Linux
    monkeypatch.setattr(S, "_seal", lambda number: False)
    with pytest.raises(S.Unavailable, match="nothing was run"):
        S.private_file("harbor-order", b"{}")
    with pytest.raises(S.Unavailable):
        S.shell(["true"])
    assert S.private_file("harbor-report").fileno() >= 0     # empty: sealed only when it is read


def test_a_document_that_can_not_be_sealed_is_not_read(ready, monkeypatch):
    from service import documents
    monkeypatch.setattr(S, "F_ADD_SEALS", 1024 + 9)
    monkeypatch.setattr(S, "_seal", lambda number: False)
    monkeypatch.setattr(documents, "_contained", lambda argv, workdir, **k: list(argv))
    monkeypatch.setattr(documents.subprocess, "Popen", lambda *a, **k: pytest.fail("a reader was started"))
    with pytest.raises(ValueError, match=documents.LINUX_NO_SANDBOX[:30]):
        documents.read_contained("a.pdf", b"%PDF-1.4")


def test_the_helper_refuses_an_order_that_could_still_be_changed(tmp_path, monkeypatch):
    order = tmp_path / "order"
    order.write_text(json.dumps({"policy": good(), "argv": ["true"]}))
    with open(order) as given:
        monkeypatch.setattr(jail, "ORDER", given.fileno())
        with pytest.raises(jail.Refused, match="could still be changed"):
            jail._order()


@pytest.mark.skipif(not hasattr(os, "memfd_create"), reason="memfd and its seals are Linux's")
def test_the_helper_takes_an_order_only_once_it_is_sealed(monkeypatch):
    text = json.dumps({"policy": good(), "argv": ["true"]}).encode()
    unsealed = os.fdopen(os.memfd_create("x", os.MFD_ALLOW_SEALING), "w+b", buffering=0)
    unsealed.write(text)
    monkeypatch.setattr(jail, "ORDER", unsealed.fileno())
    with pytest.raises(jail.Refused, match="could still be changed"):
        jail._order()
    sealed = S.private_file("harbor-order", text)
    monkeypatch.setattr(jail, "ORDER", sealed.fileno())
    assert jail._order()[1] == ["true"]

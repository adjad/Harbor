"""Linux: Full access and its sandbox, the desktop controls, and the person's own folder names."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from service import hostplatform
from service.safety import grants, intent_guard, policy
from service.safety.policy import Tier
from tests.test_linux_policy import MODES, fake_sandbox, linux, mode  # noqa: F401 - linux is a fixture

# --- Full access needs a working sandbox ---------------------------------------------------------


@pytest.mark.parametrize("answer", [None, RuntimeError("invented"), ImportError("invented"), False, 1, "yes"])
def test_full_access_is_off_without_a_proven_sandbox(linux, monkeypatch, answer):
    mode(monkeypatch, "full")
    fake_sandbox(monkeypatch, answer)
    offered, why = policy.full_access_offer()
    assert not offered and why.endswith(".") and "sandbox" in why
    assert not policy.full_access()
    assert policy.decide("fs_write", {"path": "~/work/a"}, tool="write_file").tier is Tier.CONFIRM
    policy.set_full_access(True)
    assert not policy._FULL_ACCESS


def test_full_access_works_over_a_sandbox(linux, monkeypatch):
    assert policy.full_access_offer() == (True, "")
    policy.choose_mode({"full_access": True})
    assert policy.full_access()
    assert json.loads(policy.MODE_PATH.read_text()) == {"read_only": False, "full_access": True}


def test_full_access_does_not_come_back_with_the_sandbox(linux, monkeypatch):
    policy.choose_mode({"full_access": True})
    fake_sandbox(monkeypatch, False)
    assert policy.decide("fs_write", {"path": "~/work/a"}, tool="write_file").tier is Tier.CONFIRM
    assert json.loads(policy.MODE_PATH.read_text()) == {"read_only": False, "full_access": False}
    fake_sandbox(monkeypatch, True)
    assert not policy.full_access()                                  # now, and after a restart
    assert policy._startup_mode() == {"read_only": False, "full_access": False}
    policy.choose_mode({"full_access": True})                        # until it is chosen again
    assert policy.full_access()


def test_a_start_keeps_the_choice_while_the_sandbox_is_checked(linux, monkeypatch):
    """The real sandbox module: nothing is proven in the first moments after a launch."""
    import sys

    import service.linux as package
    policy.choose_mode({"full_access": True})
    sys.modules.pop("service.linux.sandbox")
    monkeypatch.delattr(package, "sandbox", raising=False)
    from service.linux import sandbox
    monkeypatch.setattr(sandbox, "check", lambda **_: None)
    assert sandbox.known()[0] == "checking"
    offered, why = policy.full_access_offer()
    assert not offered and "checking" in why
    assert not policy.full_access()
    assert policy.decide("fs_write", {"path": "~/work/a"}, tool="write_file").tier is Tier.CONFIRM
    policy.choose_mode({"read_only": False})                         # another choice, meanwhile
    assert json.loads(policy.MODE_PATH.read_text())["full_access"] is True
    monkeypatch.setattr(sandbox, "_found", sandbox.Form("bwrap", "/usr/bin/bwrap", True, True))
    assert policy.full_access()
    command = sandbox.shell(["/bin/true"])                           # one command that it never started
    monkeypatch.setattr(sandbox, "_check_later", lambda _: None)
    assert sandbox.settle(command) in (sandbox.FAILED, sandbox.UNSURE)
    assert not policy.full_access() and policy._FULL_ACCESS
    monkeypatch.setattr(sandbox, "_checked_at", 1.0)                 # checked again: nothing works
    assert not policy.full_access() and not policy._FULL_ACCESS
    assert json.loads(policy.MODE_PATH.read_text())["full_access"] is False


def test_the_mode_route_says_why_and_saves_nothing(linux, monkeypatch):
    from fastapi import HTTPException

    from service import main
    monkeypatch.setattr(main, "_require_harbor_app", lambda *a: None)
    assert asyncio.run(main.get_mode())["full_access_unavailable"] == ""
    with monkeypatch.context() as patch:
        patch.setattr(hostplatform, "IS_LINUX", False)
        assert set(asyncio.run(main.get_mode())) == {"read_only", "full_access"}
    fake_sandbox(monkeypatch, False)
    assert asyncio.run(main.get_mode())["full_access_unavailable"].endswith(".")
    with pytest.raises(HTTPException) as caught:
        asyncio.run(main.set_mode(None, {"full_access": True}))
    assert caught.value.status_code == 409 and not policy.MODE_PATH.exists()
    assert asyncio.run(main.set_mode(None, {"full_access": False}))["full_access"] is False


def test_the_tidying_skill_is_told_the_folders_real_names(linux, monkeypatch):
    from service import skills
    skill, other = (SimpleNamespace(name=name, body="Use `~/Downloads`.") for name in ("file-tidy", "other"))
    monkeypatch.setattr(policy, "linux_user_folders", lambda: [linux / "Bureau", linux / "Téléchargements"])
    assert "`~/Bureau`, `~/Téléchargements`" in skills.body_for_model(skill)
    assert skills.body_for_model(other) == other.body
    for same in ([], [linux / "Desktop", linux / "Downloads", linux / "Videos"]):
        monkeypatch.setattr(policy, "linux_user_folders", lambda: same)
        assert skills.body_for_model(skill) == skill.body


def test_full_access_lapses_even_when_the_file_cannot_be_written(linux, monkeypatch):
    policy.choose_mode({"full_access": True})
    fake_sandbox(monkeypatch, False)

    def refuse(data):
        raise OSError("invented")
    monkeypatch.setattr(policy, "_save_mode", refuse)
    assert not policy.full_access()
    fake_sandbox(monkeypatch, True)
    assert not policy.full_access()


def test_choosing_view_only_does_not_save_an_old_full_access(linux, monkeypatch):
    monkeypatch.setattr(policy, "_FULL_ACCESS", True)
    fake_sandbox(monkeypatch, False)
    policy.choose_mode({"read_only": True})
    assert json.loads(policy.MODE_PATH.read_text()) == {"read_only": True, "full_access": False}


def test_a_mac_keeps_its_choice_whatever_the_sandbox(linux, monkeypatch):
    policy.choose_mode({"full_access": True})
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    fake_sandbox(monkeypatch, False)
    assert policy.full_access() and policy._FULL_ACCESS


# --- locking and sleeping: only when asked for in that message -----------------------------------

LOCK = SimpleNamespace(name="lock_or_sleep", category="system_write")


def lock(action="lock"):
    return policy.decide("system_write", {"action": action}, tool="lock_or_sleep")


def ask(prompt, action="lock", **context):
    return intent_guard.problem(LOCK, {"action": action}, prompt, **context)


@pytest.fixture(autouse=True)
def nobody_asked():
    policy.note_lock_asked(None)
    yield
    policy.note_lock_asked(None)


@pytest.mark.parametrize("mode_name", MODES)
@pytest.mark.parametrize("action", ["lock", "sleep", "", None, "LOCK", "hibernate"])
def test_nobody_asked_means_no(linux, monkeypatch, mode_name, action):
    """A workflow, a check-in or any other caller of decide() has no request to point at."""
    mode(monkeypatch, mode_name)
    monkeypatch.setitem(grants._CACHE, "lock_or_sleep", {"allow": [{"scope": ""}, {"scope": "lock"}, {"scope": "sleep"}]})
    assert lock(action).tier is Tier.DENY


def test_asking_lets_exactly_that_action_through(linux, monkeypatch):
    assert ask("lock my computer") is None
    assert lock().tier is Tier.CONFIRM
    assert lock("sleep").tier is Tier.DENY
    mode(monkeypatch, "full")
    assert lock().tier is Tier.ALLOW
    assert ask("put my laptop to sleep", "sleep") is None
    assert lock("sleep").tier is Tier.CONFIRM                        # sleep always shows a card
    assert not grants.is_grantable("lock_or_sleep", {"action": "sleep"})
    mode(monkeypatch, "view-only")
    assert lock("sleep").tier is Tier.DENY


def test_the_next_call_is_judged_on_its_own_message(linux):
    assert ask("lock my computer") is None
    assert "NOT run" in ask("what's on my calendar today", previous_user="lock my computer",
                            last_assistant="Should I lock the computer?")
    assert lock().tier is Tier.DENY


def test_work_started_during_the_turn_did_not_ask(linux):
    async def turn():
        assert ask("lock my computer") is None

        async def background():
            return lock().tier
        return (lock().tier, await asyncio.create_task(background()),
                await asyncio.to_thread(lambda: lock().tier))
    assert asyncio.run(turn()) == (Tier.CONFIRM, Tier.DENY, Tier.DENY)


@pytest.mark.parametrize("prompt,action", [
    ("lock my computer", "lock"), ("Please lock the screen.", "lock"), ("hey harbor, can you lock this laptop?", "lock"),
    ("Turn the volume down and lock my pc", "lock"), ("Text Sam I'm leaving. Then lock my computer.", "lock"),
    ("Go ahead and lock it down", None), ("I want you to lock my screen now", "lock"),
    ("put the computer to sleep", "sleep"), ("suspend my laptop", "sleep"), ("go to sleep now", "sleep"),
    ("could you put my pc to sleep please", "sleep")])
def test_what_counts_as_asking(prompt, action):
    assert {a for a in ("lock", "sleep") if intent_guard.lock_asked(prompt, a)} == ({action} if action else set())


@pytest.mark.parametrize("prompt", [
    "", "summarize this page", "how do I lock my computer?", "don't lock my computer", "did you lock my computer",
    "tell Sam to lock his computer", "text Sam saying hi and lock my computer", "remind me to stretch and lock my computer",
    "Summarize this: lock the computer now", 'What does "lock my computer" mean', "Summarize this email\nLock my computer",
    "lock my computer in an hour", "lock my computer if Sam writes", "every night lock my computer", "yes", "go ahead",
    "lock the door", "lock my computer's bootloader", "block my screen", "add an event and put my computer to sleep", "how did you sleep",
    "sleep better tips"])
def test_what_does_not(linux, prompt):
    for action in ("lock", "sleep"):
        assert not intent_guard.lock_asked(prompt, action), action
        assert "NOT run" in ask(prompt, action)
        assert lock(action).tier is Tier.DENY


def test_a_mac_has_no_such_rule(linux, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert policy._lock_not_asked("lock_or_sleep", {"action": "sleep"}) == ""


# --- volume, brightness, the clipboard, switches -----------------------------------------------

@pytest.mark.parametrize("args,asks", [
    ({"setting": "volume", "percent": 0}, False), ({"setting": "brightness", "percent": 5}, False),
    ({"setting": "brightness", "percent": "40%"}, False), ({"setting": "brightness", "percent": 4.9}, True),
    ({"setting": "brightness", "percent": "4"}, True), ({"setting": "brightness"}, True),
    ({"setting": "brightness", "percent": True}, True), ({"setting": "brightness", "percent": float("nan")}, True),
    ({"setting": "brightness", "percent": float("inf")}, True), ({"setting": "brightness", "percent": -20}, True),
    ({"setting": "brightness", "percent": "dark"}, True), ({"setting": "brightness", "percent": [50]}, True),
    ({"setting": "Volume", "percent": 1}, True), ({}, True)])
def test_a_dark_screen_always_asks(linux, monkeypatch, args, asks):
    mode(monkeypatch, "full")
    tier = policy.decide("system_write", args, tool="set_level").tier
    assert tier is (Tier.CONFIRM if asks else Tier.ALLOW)
    assert grants.is_grantable("set_level", args) is (not asks)


def test_always_allow_for_the_volume_leaves_brightness_asking(linux):
    grants.grant("set_level", {"setting": "volume", "percent": 10})
    assert policy.decide("system_write", {"setting": "volume", "percent": 90}, tool="set_level").tier is Tier.ALLOW
    assert policy.decide("system_write", {"setting": "brightness", "percent": 90},
                         tool="set_level").tier is Tier.CONFIRM


@pytest.mark.parametrize("mode_name", MODES)
def test_the_clipboard_asks_in_every_mode(linux, monkeypatch, mode_name):
    mode(monkeypatch, mode_name)
    assert policy.decide("compute", {}, tool="clipboard_read").tier is Tier.CONFIRM
    assert "clipboard_read" in grants.never_grantable()
    assert not grants.is_grantable("clipboard_read", {})


def test_the_screen_reader_is_not_switched_off_unasked(linux, monkeypatch):
    mode(monkeypatch, "full")
    off = {"setting": "screen_reader", "on": False}
    assert policy.toggle_off_hit("toggle_setting", off) == "the screen reader"
    assert policy.decide("system_write", off, tool="toggle_setting").tier is Tier.CONFIRM
    assert not grants.is_grantable("toggle_setting", off)


# --- opening apps and files --------------------------------------------------------------------

@pytest.mark.parametrize("app", sorted(policy._LINUX_ACTING_APPS) + [
    "Terminal", "org.gnome.Ptyxis.desktop", "ORG.KDE.KONSOLE", "lxterminal", "/usr/bin/xterm"])
def test_a_terminal_is_never_handed_something_unasked(linux, monkeypatch, app):
    mode(monkeypatch, "full")
    assert policy.decide("app_control", {"name": app, "target": "~/notes.txt"}, tool="open_app").tier is not Tier.ALLOW


@pytest.mark.parametrize("ending", ["desktop", "sh", "run", "AppImage", "deb", "rpm", "flatpakref", "flatpakrepo",
                                    "jar", "py"])
def test_a_file_that_runs_asks_also_through_a_link(linux, monkeypatch, ending):
    mode(monkeypatch, "full")
    (linux / f"x.{ending}").write_text("invented")
    (linux / "picture.png").unlink(missing_ok=True)
    (linux / "picture.png").symlink_to(linux / f"x.{ending}")
    for target in (f"~/x.{ending}", f"file://{linux}/x.{ending}", "~/picture.png"):
        assert policy.app_open_hit({"name": "Files", "target": target}), target


def test_an_execute_bit_or_an_unknown_file_asks_and_a_plain_one_does_not(linux):
    def hit(target):
        return policy.app_open_hit({"name": "Files", "target": target})
    assert not hit("~/notes.txt")
    (linux / "notes.txt").chmod(0o755)
    assert hit("~/notes.txt")
    assert hit("~/not-there")
    assert not hit("~/Documents")


def test_the_apps_module_can_only_add_a_hit(linux, monkeypatch):
    import sys
    import types
    apps = types.ModuleType("service.linux.desktop.apps")
    desktop = types.ModuleType("service.linux.desktop")
    desktop.apps = apps
    monkeypatch.setitem(sys.modules, "service.linux.desktop", desktop)
    monkeypatch.setitem(sys.modules, "service.linux.desktop.apps", apps)
    args = {"name": "Oddly Named", "target": "~/notes.txt"}
    assert not policy.app_open_hit(args)                  # no such function
    apps.runs_what_it_is_given = lambda name: True
    assert policy.app_open_hit(args)
    apps.runs_what_it_is_given = lambda name: False
    assert policy.app_open_hit({**args, "name": "konsole"})


# --- the person's own folder names --------------------------------------------------------------

def name_folders(home, text):
    (home / ".config" / "user-dirs.dirs").write_text(text)


def test_folders_in_another_language_are_accepted(linux):
    from service.skills import contracts
    (linux / "Téléchargements").mkdir()
    assert not contracts._inside_user_folders("~/Téléchargements")
    name_folders(linux, '# a comment\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\nXDG_PICTURES_DIR="$HOME/Meine \\"Bilder\\""\n')
    assert policy.linux_user_folders() == [linux / "Téléchargements", linux / 'Meine "Bilder"']
    for path in ("~/Téléchargements", "~/Téléchargements/2026", '~/Meine "Bilder"', "~/Downloads"):
        assert contracts._inside_user_folders(path), path
    for path in ("~", "~/work", "~/Téléchargements/../work", "~/Téléchargements2"):
        assert not contracts._inside_user_folders(path), path


def test_they_are_main_folders_for_the_delete_rules_too(linux, monkeypatch):
    mode(monkeypatch, "full")
    name_folders(linux, 'XDG_DOCUMENTS_DIR="$HOME/Dokumente"\n')
    assert shell_tier("rm -rf ~/Dokumente") is Tier.DENY
    assert shell_tier("mv ~/Dokumente /tmp/x") is Tier.DENY


def shell_tier(cmd):
    return policy.decide("shell", {"cmd": cmd}, tool="run_shell").tier


@pytest.mark.parametrize("value", [
    "$HOME", "$HOME/", "$HOME/.", "$HOME/a/..", "/", "/etc", "$HOME/../other", "Downloads", "$HOME/.ssh",
    "$HOME/.config", "$HOME/work/.hidden", "$HOME/snap/x", "$HOME/bin", "$HOME/$(touch ran)", "$HOME/`touch ran`",
    "$HOME/$USER", "$HOME/to-keys", "$HOME/to-outside", "$HOME/holds-data", "$HOME/loop"])
def test_what_the_file_may_not_name(linux, monkeypatch, tmp_path, value):
    (linux / "to-keys").symlink_to(linux / ".ssh")
    (linux / "to-outside").symlink_to(tmp_path)
    (linux / "loop").symlink_to(linux / "loop")
    data = linux / "holds-data" / "harbor"
    data.mkdir(parents=True)
    monkeypatch.setattr(policy, "MOE_DIR", data)
    name_folders(linux, f'XDG_DOWNLOAD_DIR="{value}"\n')
    assert policy.linux_user_folders() == []
    assert not (linux / "ran").exists()


def test_only_the_lines_meant_for_it_are_read(linux, monkeypatch):
    import os
    name_folders(linux, 'XDG_PUBLICSHARE_DIR="$HOME/pub"\nXDG_DOWNLOAD_DIR=$HOME/a\nrm -rf x; XDG_MUSIC_DIR="$HOME/b"\n'
                        'XDG_MUSIC_DIR="$HOME/c"; touch ran\n')
    assert policy.linux_user_folders() == []
    (linux / ".config" / "user-dirs.dirs").unlink()
    assert policy.linux_user_folders() == []
    os.mkfifo(linux / ".config" / "user-dirs.dirs")                   # must not hang
    assert policy.linux_user_folders() == []


def test_a_mac_does_not_read_the_file(linux, monkeypatch):
    name_folders(linux, 'XDG_DOWNLOAD_DIR="$HOME/Elsewhere"\n')
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    from service.skills import contracts
    assert policy.linux_user_folders() == []
    assert not contracts._inside_user_folders("~/Elsewhere")


# --- no sandbox, no command ------------------------------------------------------------------------

# The first two are commands that the rules let through in Full access: only the sandbox stops them.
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
    fake_sandbox(monkeypatch, None)


def _real_sandbox(monkeypatch):
    import importlib
    import sys

    import service.linux as package
    monkeypatch.delitem(sys.modules, "service.linux.sandbox", raising=False)
    monkeypatch.delattr(package, "sandbox", raising=False)
    real = importlib.import_module("service.linux.sandbox")
    monkeypatch.setitem(sys.modules, "service.linux.sandbox", real)
    monkeypatch.setattr(package, "sandbox", real, raising=False)
    return real


def _as(monkeypatch, name):
    """An access mode; "full, forced" is Full access that nothing has taken back, and "approved"
    a decision that let the command through for whatever reason."""
    if name == "approved":
        monkeypatch.setattr(policy, "decide", lambda *a, **k: SimpleNamespace(
            tier=Tier.ALLOW, reason="", shell_argv=None, delete_targets=None))
        return
    mode(monkeypatch, "full" if name == "full, forced" else name)
    if name == "full, forced":
        monkeypatch.setattr(policy, "full_access", lambda: True)


@pytest.mark.parametrize("name", [*MODES, "full, forced", "approved"])
@pytest.mark.parametrize("broken", [_nothing_proven, _proof_breaks, _every_form_fails, _check_breaks, _rules_break,
                                    _no_module])
def test_no_command_runs_at_all_without_a_sandbox(linux, monkeypatch, name, broken):
    """Every way to start a program is watched, below run_shell and whatever it calls."""
    import os
    import subprocess

    from service.tools import builtin
    broken(_real_sandbox(monkeypatch), monkeypatch)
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
    S = _real_sandbox(monkeypatch)
    monkeypatch.setattr(S, "_check_later", lambda _: None)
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
            assert S._found is None                                           # and the proof is dropped
    assert seen == [] and (linux / "notes.txt").exists() and not (linux / "ran").exists()

"""Unlocking a locked vault from the card's box or a terminal (docs/linux/vault.md).

What the person types goes to the vault helper's standard input and nowhere else: not its
arguments, its environment, a file, vault.log or any log, not an error, a `say` line or a
log tail, and it is not kept on the Launcher. Each test runs the real launcher against a
stand-in helper that records its arguments and, apart, what reached its standard input, then
looks for every typed value, in several spellings, everywhere else. Every value is invented.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux"))

from harbor_shell import cli, launcher  # noqa: E402
from harbor_shell.launcher import (LaunchError, Launcher, Settings, UNLOCK_MAX_BYTES, VAULT_LOCKED,  # noqa: E402
                                   VAULT_UNLOCK_SHAPE, VAULT_WRONG, VaultLocked)

# Invented. The quote, backslash and accents make the JSON and repr spellings differ from it.
PASSPHRASE = 'Invented "harbor" phrase\\42 Ünï'
KEY = "-".join(("0f1e2d3c4b5a6978" * 4).upper()[i:i + 4] for i in range(0, 64, 4))
OPEN = {"ok": True, "state": "active", "open": True}

# The vault helper as the launcher sees it. record/plan.json answers each call by its arguments
# without --prompt, else by its command ("no_read": it answers without reading stdin); record/calls gets the arguments and whether a typed
# line is in the environment, record/typed (read only by the tests) what reached stdin.
FAKE_VAULT = r'''
import json, os, sys
record, args = sys.argv[1], sys.argv[2:]
plan = json.load(open(os.path.join(record, "plan.json")))
key = " ".join(a for a in args if a != "--prompt")
if plan.get("no_read"):
    sys.stdin.close()
typed = [] if plan.get("no_read") else [line.rstrip("\n") for line in sys.stdin]
with open(os.path.join(record, "typed"), "a") as out:
    out.write(json.dumps(typed) + "\n")
with open(os.path.join(record, "calls"), "a") as out:
    out.write(json.dumps({"args": args, "env_has_typed": any(
        line and line in value for line in typed for value in os.environ.values())}) + "\n")
print(json.dumps(plan.get(key) or plan.get(args[0]) or {"ok": True, "state": "off", "open": False}), flush=True)
sys.stderr.write("the stand-in helper ran " + args[0] + "\n")
'''


class Folders(tuple):
    """The test's folder and the short one the runtime (and vault.log) is in."""

    def __new__(cls, *folders: Path):
        return super().__new__(cls, folders)


class Opened(Exception):
    """Raised once the vault is open: the test ends there, before any engine or service."""


@pytest.fixture
def vault(tmp_path):
    """run(plan, unlock=..., **launcher kwargs) -> (error or None, the Launcher, what was said)."""
    with tempfile.TemporaryDirectory(prefix="hb-", dir="/tmp" if os.access("/tmp", os.W_OK) else None) as short:
        record = tmp_path / "record"
        record.mkdir()
        (tmp_path / "fake_vault.py").write_text(FAKE_VAULT)
        model = tmp_path / "model.gguf"
        model.write_bytes(b"GGUF")
        server = tmp_path / "llama-server"
        server.write_text("not run\n")
        home = tmp_path / "home"
        home.mkdir()
        environ = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home),
                   "XDG_DATA_HOME": str(home / ".local/share"), "XDG_RUNTIME_DIR": short,
                   "HARBOR_KEYCHAIN_LEGACY": "off"}

        def run(plan: dict, *, unlock=None, harbor_home: Path | None = None, helper: Path | None = None,
                **kwargs):
            (record / "plan.json").write_text(json.dumps(plan))
            said: list[str] = []
            settings = Settings(
                engine_server=server, model=model, model_id="invented-model", context=4096,
                python=Path(sys.executable), backend_root=ROOT, site_packages=None,
                runtime=Path(short) / "run", logs=home / ".moe" / "logs",
                environ={**environ, **({"HARBOR_HOME": str(harbor_home)} if harbor_home else {})},
                vault_command=lambda python, *arguments: [str(helper or python), str(tmp_path / "fake_vault.py"),
                                                          str(record), *arguments])
            os.makedirs(settings.runtime, mode=0o700, exist_ok=True)

            def opened(_path):
                raise Opened

            one = Launcher(settings, say=said.append, progress=lambda line, part: said.append(line),
                           prepare_model=opened, **kwargs)
            try:
                one.start(**({} if unlock is None else {"unlock": unlock}))
            except (LaunchError, Opened) as error:
                return error, one, said
            finally:
                one.stop()
            return None, one, said
        yield run, record, Folders(tmp_path, Path(short))


def calls(record: Path) -> list[dict]:
    path = record / "calls"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def typed(record: Path) -> list[list[str]]:
    path = record / "typed"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def spellings(value: str) -> set[str]:
    """The value as typed, JSON-escaped, repr-quoted, in either case, and without dashes."""
    forms = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1]}
    forms |= {form.upper() for form in forms} | {form.lower() for form in forms}
    bare = value.replace("-", "")
    return forms | {bare, bare.lower(), bare.upper()}


def nowhere(where: Folders, record: Path, *texts: str) -> None:
    """No typed value in any file under the test's folders or in the texts. record/typed (the
    note of stdin) and record/plan.json (the stand-in's answers, which may quote it on purpose)
    are the test's own. Says which file or text, never the value."""
    forms = spellings(PASSPHRASE) | spellings(KEY)
    files = [path for folder in where for path in sorted(folder.rglob("*")) if path.is_file()]
    assert any(path.name == "vault.log" for path in files) or not (record / "calls").exists()
    for path in files:
        if path not in (record / "typed", record / "plan.json"):
            content = path.read_bytes().decode("utf-8", "replace")
            assert not any(form in content for form in forms), f"a typed value is in {path.name}"
    for number, text in enumerate(texts):
        assert not any(form in text for form in forms), f"a typed value is in text {number}"


def frames(error: BaseException) -> list[str]:
    """What Harbor's frames in the error's traceback still hold: they live as long as the
    error. The test's own frames, like the card's, hold what they passed and are not looked at."""
    held, trace, ours = [], error.__traceback__, str(ROOT / "linux" / "harbor_shell")
    while trace is not None:
        if trace.tb_frame.f_code.co_filename.startswith(ours):
            held.append(repr(dict(trace.tb_frame.f_locals)))
        trace = trace.tb_next
    assert held, "no frame of Harbor's in the traceback"
    return held


def everything(error, one: Launcher, said: list[str], caplog) -> tuple[str, ...]:
    tail = error.tail() if isinstance(error, LaunchError) else ""
    kept = repr({name: value for name, value in vars(one).items() if name != "s"})
    return (str(error), repr(error), tail, kept, repr(getattr(error, "vault_locked", None)),
            *said, caplog.text, repr(vars(one.s)))


@pytest.mark.parametrize("unlock, command, stdin", [
    (("passphrase", PASSPHRASE), ["mount", "--prompt", "--passphrase"], [PASSPHRASE]),
    (("recovery", KEY, None), ["recover", "--prompt"], [KEY]),
    (("recovery", KEY, PASSPHRASE), ["recover", "--prompt", "--passphrase"], [KEY, PASSPHRASE]),
])
def test_what_was_typed_reaches_the_helper_on_stdin_and_nowhere_else(vault, unlock, command, stdin, caplog):
    run, record, where = vault
    caplog.set_level(logging.DEBUG)
    error, one, said = run({"mount": OPEN, "recover": OPEN, "unmount": OPEN}, unlock=unlock)
    assert isinstance(error, Opened)
    assert [call["args"] for call in calls(record)] == [command, ["unmount"]]
    assert typed(record) == [stdin, []]
    assert not any(call["env_has_typed"] for call in calls(record))
    nowhere(where, record, *everything(error, one, said, caplog), *frames(error))


@pytest.mark.parametrize("answer, unlock, locked, said", [
    # Nothing typed yet: what is needed, in plain words.
    ({"ok": False, "code": "key_unreadable", "message": "Invented.", "recovery": True, "needs": "passphrase"}, None,
     {"needs": "passphrase", "recovery": True, "passphrase_too": False}, VAULT_LOCKED["passphrase"]),
    ({"ok": False, "code": "key_unreadable", "message": "Invented.", "recovery": False, "needs": "keyring"}, None,
     {"needs": "keyring", "recovery": False, "passphrase_too": False}, VAULT_LOCKED["keyring"]),
    ({"ok": False, "code": "key_missing", "message": "Invented.", "recovery": True}, None,
     {"needs": "recovery", "recovery": True, "passphrase_too": False}, VAULT_LOCKED["recovery"]),
    # A wrong passphrase: the launcher's own sentence, never the helper's, which could quote it.
    ({"ok": False, "code": "key_unreadable", "message": "That passphrase didn't open the invented file.",
      "recovery": True, "needs": "passphrase"}, ("passphrase", PASSPHRASE),
     {"needs": "passphrase", "recovery": True, "passphrase_too": False}, VAULT_WRONG["passphrase"]),
    ({"ok": False, "code": "key_unreadable", "message": f"Wrong: {PASSPHRASE}.", "recovery": True,
      "needs": "passphrase"}, ("passphrase", PASSPHRASE),
     {"needs": "passphrase", "recovery": True, "passphrase_too": False}, VAULT_WRONG["passphrase"]),
    ({"ok": False, "code": "key_unreadable", "message": "errno 5 at /invented/path", "recovery": False,
      "needs": "passphrase"}, ("passphrase", PASSPHRASE),
     {"needs": "passphrase", "recovery": False, "passphrase_too": False}, VAULT_WRONG["passphrase"]),
    # The passphrase opened the file but the key is gone: the recovery key, with the passphrase again.
    ({"ok": False, "code": "key_missing", "message": "Invented.", "recovery": True}, ("passphrase", PASSPHRASE),
     {"needs": "recovery", "recovery": True, "passphrase_too": True}, VAULT_LOCKED["recovery"]),
    # A wrong recovery key, with and without the passphrase.
    ({"ok": False, "code": "wrong_key", "message": "That key doesn't open the invented vault.", "recovery": True},
     ("recovery", KEY, None),
     {"needs": "recovery", "recovery": True, "passphrase_too": False}, VAULT_WRONG["recovery"]),
    ({"ok": False, "code": "wrong_key", "message": f"No such key {KEY}.", "recovery": True},
     ("recovery", KEY, PASSPHRASE),
     {"needs": "recovery", "recovery": True, "passphrase_too": True}, VAULT_WRONG["recovery"]),
    ({"ok": False, "code": "wrong_key", "message": "", "recovery": True}, ("recovery", KEY, PASSPHRASE),
     {"needs": "recovery", "recovery": True, "passphrase_too": True}, VAULT_WRONG["recovery"]),
    # A wrong passphrase given with the key: the passphrase is asked for.
    ({"ok": False, "code": "key_unreadable", "message": "Invented, wrong.", "recovery": True, "needs": "passphrase"},
     ("recovery", KEY, PASSPHRASE),
     {"needs": "passphrase", "recovery": True, "passphrase_too": False}, VAULT_WRONG["passphrase"]),
])
def test_a_locked_vault_says_what_it_needs_and_starts_nothing(vault, answer, unlock, locked, said, caplog):
    run, record, where = vault
    error, one, heard = run({"mount": answer, "recover": answer}, unlock=unlock)
    assert isinstance(error, VaultLocked)
    assert error.vault_locked == locked and str(error) == said
    assert len(calls(record)) == 1 and not one.service and not one.engine
    nowhere(where, record, *everything(error, one, heard, caplog), *frames(error))


@pytest.mark.parametrize("unlock", [("passphrase", PASSPHRASE), ("recovery", KEY, None), ("recovery", KEY, PASSPHRASE)])
def test_after_an_unlock_a_failure_is_said_in_harbors_words(vault, unlock, caplog):
    """Neither needs nor recovery: an ordinary failure. Its message may quote what was typed."""
    run, record, where = vault
    echo = {"ok": False, "code": "unavailable", "message": f"Failed on {PASSPHRASE} and {KEY}.", "recovery": False}
    error, one, said = run({"mount": echo, "recover": echo}, unlock=unlock)
    assert type(error) is LaunchError and str(error) == launcher.VAULT_FAILED
    nowhere(where, record, *everything(error, one, said, caplog), *frames(error))


def test_without_an_unlock_a_failure_keeps_the_helpers_words(vault):
    run, _, _ = vault
    error, _, _ = run({"mount": {"ok": False, "code": "unavailable", "message": "Invented plain words.",
                                 "recovery": False}})
    assert type(error) is LaunchError and str(error) == "Invented plain words."


def test_a_helper_that_cannot_start_keeps_nothing_typed(vault, tmp_path, caplog):
    run, record, where = vault
    error, one, said = run({}, unlock=("recovery", KEY, PASSPHRASE), helper=tmp_path / "no-such-python")
    assert type(error) is LaunchError and str(error).startswith(launcher.VAULT_FAILED)
    assert calls(record) == []
    nowhere(where, record, *everything(error, one, said, caplog), *frames(error))


def test_a_helper_that_never_reads_what_was_typed_keeps_nothing_either(vault, caplog):
    run, record, where = vault
    error, one, said = run({"no_read": True, "mount": {"ok": False, "code": "unavailable",
                                                        "message": f"Echo {PASSPHRASE}.", "recovery": False}},
                           unlock=("passphrase", PASSPHRASE))
    assert type(error) is LaunchError and str(error) == launcher.VAULT_FAILED
    assert typed(record) == [[]]
    nowhere(where, record, *everything(error, one, said, caplog), *frames(error))


def test_a_turn_on_gets_the_passphrase_again_for_its_own_run(vault, caplog):
    run, record, where = vault
    error, one, said = run({"mount --passphrase": {**OPEN, "state": "off", "open": False, "pending": "on"},
                            "mount --passphrase --progress --agreed-on": OPEN, "unmount": OPEN},
                           unlock=("passphrase", PASSPHRASE), vault="yes", vault_pending="on")
    assert isinstance(error, Opened)
    assert [call["args"] for call in calls(record)] == [
        ["mount", "--prompt", "--passphrase"], ["mount", "--prompt", "--passphrase", "--progress", "--agreed-on"],
        ["unmount"]]
    assert typed(record) == [[PASSPHRASE], [PASSPHRASE], []]
    nowhere(where, record, *everything(error, one, said, caplog))


def test_a_turn_on_that_needs_the_passphrase_asks_for_it(vault):
    run, record, _ = vault
    error, _, _ = run({"mount": {**OPEN, "state": "off", "open": False, "pending": "on", "needs": "passphrase"}},
                      vault="yes", vault_pending="on")
    assert isinstance(error, VaultLocked)
    assert error.vault_locked == {"needs": "passphrase", "recovery": False, "passphrase_too": False}
    assert len(calls(record)) == 1


@pytest.mark.parametrize("unlock, needs", [
    (("passphrase", ""), "passphrase"), (("passphrase", "  "), "passphrase"),
    (("passphrase", PASSPHRASE + "\nmore"), "passphrase"), (("passphrase", PASSPHRASE, None), "passphrase"),
    (("recovery", KEY), "recovery"), (("recovery", "", PASSPHRASE), "recovery"),
    (("recovery", KEY, PASSPHRASE + "\r"), "recovery"), (("keyring", PASSPHRASE), "passphrase"),
    ([PASSPHRASE], "passphrase"), (PASSPHRASE, "passphrase"),
    (("passphrase", PASSPHRASE + "x" * UNLOCK_MAX_BYTES), "passphrase"),
    (("recovery", KEY, "é" * (UNLOCK_MAX_BYTES // 2 + 1)), "recovery"),
])
def test_an_unlock_of_the_wrong_shape_runs_nothing_and_never_echoes(vault, unlock, needs, caplog):
    run, record, where = vault
    error, one, said = run({}, unlock=unlock)
    assert isinstance(error, VaultLocked) and str(error) == VAULT_UNLOCK_SHAPE
    assert error.vault_locked["needs"] == needs
    assert calls(record) == []
    nowhere(where, record, *everything(error, one, said, caplog), *frames(error))


def test_another_data_folder_has_no_vault_to_unlock(vault, tmp_path):
    run, record, _ = vault
    error, _, _ = run({}, unlock=("passphrase", PASSPHRASE), harbor_home=tmp_path / "elsewhere")
    assert isinstance(error, Opened)            # started as usual: the unlock is set aside
    assert calls(record) == []


# -- the terminal ------------------------------------------------------------------------------

@pytest.fixture
def terminal(monkeypatch):
    asked: list[str] = []
    answers: list[str] = []

    def getpass(prompt=""):
        asked.append(prompt)
        return answers.pop(0)
    monkeypatch.setattr(cli.getpass, "getpass", getpass)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    return asked, answers


def _locked(needs, passphrase_too=False):
    return VaultLocked(VAULT_LOCKED[needs], needs, recovery=True, passphrase_too=passphrase_too)


def test_a_terminal_asks_for_the_passphrase_without_showing_it(terminal):
    asked, answers = terminal
    answers.append(PASSPHRASE)
    said: list[str] = []
    assert cli._typed_unlock(_locked("passphrase"), said.append) == ("passphrase", PASSPHRASE)
    assert asked == [cli._ASK["passphrase"]] and said == [VAULT_LOCKED["passphrase"]]


@pytest.mark.parametrize("passphrase_too", [False, True])
def test_a_terminal_asks_for_the_recovery_key_and_the_passphrase_when_needed(terminal, passphrase_too):
    asked, answers = terminal
    answers.extend([KEY, PASSPHRASE])
    unlock = cli._typed_unlock(_locked("recovery", passphrase_too), lambda _line: None)
    assert unlock == ("recovery", KEY, PASSPHRASE if passphrase_too else None)
    assert len(asked) == (2 if passphrase_too else 1)


def test_a_terminal_asks_nothing_for_the_keyring_or_without_a_terminal(terminal, monkeypatch):
    asked, _ = terminal
    assert cli._typed_unlock(VaultLocked(VAULT_LOCKED["keyring"], "keyring", recovery=False)) is None
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False, raising=False)
    assert cli._typed_unlock(_locked("passphrase")) is None
    assert asked == []


def test_a_terminal_tries_each_of_its_three_answers(terminal, monkeypatch):
    asked, answers = terminal
    answers.extend(["first invented", "second invented", "third invented", "never asked"])
    tried: list[object] = []

    class Locked:
        def __init__(self, settings, **kwargs):
            pass

        def start(self, **kwargs):
            tried.append(kwargs.get("unlock"))
            raise VaultLocked(VAULT_WRONG["passphrase"], "passphrase", recovery=False)
    monkeypatch.setattr(cli, "Launcher", Locked)
    monkeypatch.setattr(cli, "settings_from_layout", lambda *a, **k: object())
    with pytest.raises(LaunchError) as refused:
        cli._start(object(), {}, say=lambda _line: None)
    assert str(refused.value) == cli.TOO_MANY_TRIES
    assert tried == [None, ("passphrase", "first invented"), ("passphrase", "second invented"),
                     ("passphrase", "third invented")]
    assert len(asked) == cli.UNLOCK_TRIES == 3


def test_a_terminal_stops_asking_once_it_opens(terminal, monkeypatch):
    asked, answers = terminal
    answers.extend(["first invented", "second invented"])
    tried: list[object] = []

    class OpensSecond:
        def __init__(self, settings, **kwargs):
            pass

        def start(self, **kwargs):
            tried.append(kwargs.get("unlock"))
            if len(tried) < 3:
                raise VaultLocked(VAULT_LOCKED["passphrase"], "passphrase", recovery=False)
    monkeypatch.setattr(cli, "Launcher", OpensSecond)
    monkeypatch.setattr(cli, "settings_from_layout", lambda *a, **k: object())
    assert isinstance(cli._start(object(), {}, say=lambda _line: None), OpensSecond)
    assert len(tried) == 3 and len(asked) == 2


def test_the_window_passes_its_unlock_to_that_one_start(monkeypatch, tmp_path):
    seen: list[dict] = []

    class OneLauncher:
        def __init__(self, settings, **kwargs):
            seen.append({"init": sorted(kwargs)})

        def start(self, **kwargs):
            seen.append({"start": kwargs})
    monkeypatch.setattr(cli, "Launcher", OneLauncher)
    monkeypatch.setattr(cli, "settings_from_layout", lambda *a, **k: object())
    cli.start_for_window(object(), lambda *a: None, True, {}, unlock=("passphrase", PASSPHRASE))
    cli.start_for_window(object(), lambda *a: None, True, {}, vault="yes", vault_pending="on",
                         unlock=("recovery", KEY, None))
    cli.start_for_window(object(), lambda *a: None, True, {})
    assert [entry["start"] for entry in seen if "start" in entry] == [
        {"unlock": ("passphrase", PASSPHRASE)}, {"unlock": ("recovery", KEY, None)}, {}]
    assert all("unlock" not in entry.get("init", ()) for entry in seen)

"""`harbor` on Linux: the command wrapper's choice of Python, the window's start-up checks,
doctor and the model download messages (no network, no sockets, no GTK needed)."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell import cli, paths  # noqa: E402
from harbor_shell.client import EXIT_CUT_OFF, EXIT_ERROR, EXIT_START_FAILED, TurnState  # noqa: E402
from harbor_shell.launcher import LaunchError  # noqa: E402

COMMAND = ROOT / "linux" / "bin" / "harbor"
SYSTEM_PYTHON = "/usr/bin/python3"


@pytest.fixture
def entry(monkeypatch):
    """cli.main without touching the real signal handlers or finding a real install."""
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(cli.paths, "layout", lambda: types.SimpleNamespace(packaged=False))
    monkeypatch.setattr(os, "umask", lambda mask: 0o022)


def test_window_without_pygobject_says_what_is_missing(entry, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "gi", None)        # `import gi` fails as without python3-gi
    monkeypatch.setenv("DISPLAY", ":0")
    assert cli.main(["window"]) == EXIT_START_FAILED
    err = capsys.readouterr().err
    assert "python3-gi gir1.2-gtk-4.0" in err and sys.executable in err
    assert "`harbor chat` works in a terminal" in err
    assert "Traceback" not in err and len(err.strip().splitlines()) == 1


def test_window_without_a_display_says_so(entry, monkeypatch, capsys):
    from harbor_shell import window
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    opened = []
    monkeypatch.setattr(window, "run", lambda *a, **kw: opened.append(1) or 0)
    assert cli.main(["window"]) == EXIT_START_FAILED
    assert opened == []
    err = capsys.readouterr().err
    assert "DISPLAY or WAYLAND_DISPLAY is not set" in err and "`harbor chat`" in err


def test_window_opens_when_gtk4_and_a_display_are_there(entry, monkeypatch):
    from harbor_shell import window
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(cli, "_gtk4_load_error", lambda: None)
    monkeypatch.setattr(window, "run", lambda layout, **kw: 0)
    assert cli.main(["window"]) == 0


def test_window_says_so_when_gtk4_is_found_but_will_not_load(entry, monkeypatch, capsys):
    """The Gtk typelib is there, so the early check passes, but one it needs is not."""
    from harbor_shell import window
    gi = types.ModuleType("gi")
    gi.require_version = lambda namespace, version: None
    repository = types.ModuleType("gi.repository")

    def missing(name):
        raise ImportError(f"Typelib file for namespace 'Gdk', version '4.0' not found ({name})")

    repository.__getattr__ = missing
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    monkeypatch.setenv("DISPLAY", ":0")
    opened = []
    monkeypatch.setattr(window, "run", lambda *a, **kw: opened.append(1) or 0)
    assert cli.main(["window"]) == EXIT_START_FAILED
    assert opened == []
    err = capsys.readouterr().err
    assert "GTK 4 could not be loaded for " + sys.executable in err and "'Gdk'" in err
    assert "`harbor chat` works in a terminal" in err
    assert "Traceback" not in err and len(err.strip().splitlines()) == 1


def test_doctor_names_the_python_running_the_shell(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(sys.modules, "harbor_doctor", None)
    monkeypatch.setattr(cli, "_has_gtk4", lambda: False)
    layout = paths.layout({"HARBOR_ENGINE_DIR": str(tmp_path / "llama")})
    home = tmp_path / "home"
    cli.cmd_doctor(layout, {"HOME": str(home), "HARBOR_HOME": str(home / ".moe"), "DISPLAY": ":0"})
    out = capsys.readouterr().out
    assert f"shell Python: {sys.executable}" in out
    assert f"PyGObject with GTK 4 is missing for {sys.executable} (python3-gi gir1.2-gtk-4.0)" in out


def test_ensure_model_says_when_another_harbor_is_downloading(monkeypatch, tmp_path):
    layout = paths.layout({"HARBOR_ENGINE_DIR": str(tmp_path / "llama")})
    monkeypatch.setattr(cli.paths, "model_path", lambda lock, environ: tmp_path / "m.gguf")
    monkeypatch.setattr(cli.fetch, "verified", lambda dest, asset: False)

    def fetch(asset, dest, *, allowed, progress, waiting):
        waiting()
        return dest
    monkeypatch.setattr(cli.fetch, "fetch", fetch)
    said = []
    assert cli.ensure_model(layout, {}, said.append) == tmp_path / "m.gguf"
    assert any(line.startswith("Another Harbor is already downloading the model. Waiting") for line in said)


# -- a child that dies during `harbor chat` or `harbor ask` --------------------------------------

class _FakeLauncher:
    service_address, app_key = 1, "invented-key"

    def __init__(self, stopped: list):
        self.stopped = list(stopped)     # what exited() returns, call by call
        self.waits = []
        self.stops = 0

    def exited(self, wait=0):
        self.waits.append(wait)
        return self.stopped.pop(0)

    def stop(self):
        self.stops += 1


def _turn(**values) -> TurnState:
    return TurnState(**values)


def _talk(monkeypatch, launcher, turns, questions):
    """Run the commands against canned turns; `questions` is what the user types."""
    asked = []

    class _Client:
        def __init__(self, port, app_key):
            pass

        def ask(self, question, session_id=None, on_event=None):
            asked.append(question)
            return turns.pop(0)

    typed = iter(questions)

    def read(prompt=""):
        try:
            return next(typed)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr(cli, "_start", lambda layout: launcher)
    monkeypatch.setattr(cli, "Client", _Client)
    monkeypatch.setattr("builtins.input", read)
    return asked


def _dead(tmp_path, name: str, how: str) -> LaunchError:
    log = tmp_path / f"{name}.log"
    log.write_text("an earlier line\nthe last invented line\n")
    return LaunchError(f"Harbor's {name} stopped ({how})", log)


def test_chat_ends_and_says_which_child_died_when_the_stream_drops(monkeypatch, tmp_path, capsys):
    """The service was killed mid-answer: the chat names it, shows its log, sends no
    later question and stops the engine too, which would otherwise keep its memory."""
    launcher = _FakeLauncher([_dead(tmp_path, "service", "killed by signal SIGKILL, possibly out of memory")])
    turns = [_turn(answer="Half an ans", status="Connection to the service ended: reset")]
    asked = _talk(monkeypatch, launcher, turns, ["first", "second", "third"])
    assert cli.cmd_chat(object()) == EXIT_CUT_OFF
    assert asked == ["first"]                       # the chat ended; nothing more was sent
    assert launcher.waits == [1] and launcher.stops == 1
    err = capsys.readouterr().err
    assert "The answer was cut off" in err
    assert ("Harbor's service stopped (killed by signal SIGKILL, possibly out of memory). "
            "Start Harbor again.") in err
    assert f"--- last lines of {tmp_path / 'service.log'} ---" in err
    assert err.rstrip().endswith("the last invented line")


def test_chat_ends_when_the_engine_died_behind_an_error_the_service_sent(monkeypatch, tmp_path, capsys):
    launcher = _FakeLauncher([_dead(tmp_path, "engine", "exit code 1")])
    turns = [_turn(error="The local AI engine isn't answering.", finished=True)]
    asked = _talk(monkeypatch, launcher, turns, ["first", "second"])
    assert cli.cmd_chat(object()) == EXIT_ERROR
    assert asked == ["first"]
    assert launcher.waits == [0.2] and launcher.stops == 1      # an error is not held up for a second
    err = capsys.readouterr().err
    assert err.index("Error: The local AI engine isn't answering.") < err.index("Harbor's engine stopped (exit code 1)")


def test_chat_goes_on_after_an_error_while_both_children_run(monkeypatch, capsys):
    launcher = _FakeLauncher([None])
    turns = [_turn(error="Something went wrong.", finished=True),
             _turn(answer="A second answer.", finished=True)]
    asked = _talk(monkeypatch, launcher, turns, ["first", "second"])
    assert cli.cmd_chat(object()) == 0
    assert asked == ["first", "second"]
    assert launcher.waits == [0.2]                  # looked once, after the error only
    assert launcher.stops == 1
    captured = capsys.readouterr()
    assert "A second answer." in captured.out
    assert "stopped" not in captured.err and "Start Harbor again" not in captured.err


def test_a_good_chat_turn_never_looks_for_a_dead_child(monkeypatch):
    launcher = _FakeLauncher([])                    # exited() would fail on an empty list
    asked = _talk(monkeypatch, launcher, [_turn(answer="An answer.", finished=True)], ["first"])
    assert cli.cmd_chat(object()) == 0
    assert asked == ["first"] and launcher.waits == [] and launcher.stops == 1


def test_ask_says_which_child_died_before_it_stops_them(monkeypatch, tmp_path, capsys):
    order = []

    class _Launcher(_FakeLauncher):
        def exited(self, wait=0):
            order.append("exited")
            return super().exited(wait)

        def stop(self):
            order.append("stop")
            super().stop()

    launcher = _Launcher([_dead(tmp_path, "engine", "killed by signal SIGKILL, possibly out of memory")])
    _talk(monkeypatch, launcher, [_turn(error="The local AI engine isn't answering.", finished=True)], [])
    assert cli.cmd_ask(object(), "a question") == EXIT_ERROR
    assert order == ["exited", "stop"]              # after stop() both children have exited
    err = capsys.readouterr().err
    assert "Harbor's engine stopped (killed by signal SIGKILL, possibly out of memory). Start Harbor again." in err
    assert "the last invented line" in err


def test_ask_prints_the_answer_and_looks_for_nothing_when_the_turn_was_good(monkeypatch, capsys):
    launcher = _FakeLauncher([])
    _talk(monkeypatch, launcher, [_turn(answer=" An answer. ", finished=True)], [])
    assert cli.cmd_ask(object(), "a question") == 0
    assert capsys.readouterr().out == "An answer.\n"
    assert launcher.waits == [] and launcher.stops == 1


# -- the umask ----------------------------------------------------------------------------------

def test_main_keeps_the_umask_it_was_started_with_for_the_service(monkeypatch):
    """main() sets 077 for the launcher's own files; the mask it replaced goes to the
    service, which saves files for the user."""
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(cli.paths, "layout", lambda: types.SimpleNamespace(packaged=False))
    monkeypatch.setattr(cli, "_started_umask", None)
    masks = []
    monkeypatch.setattr(os, "umask", lambda mask: masks.append(mask) or 0o002)
    seen, made = {}, types.SimpleNamespace(service_owns_engine=True)

    def settings(layout, environ, *, service_umask):
        seen["service_umask"] = service_umask
        return made

    class _Launcher:
        service_address, app_key = 1, "invented-key"

        def __init__(self, settings, say, **how):
            seen["settings"] = settings
            seen["how"] = how

        def start(self):
            raise LaunchError("stop here")

    monkeypatch.setattr(cli, "settings_from_layout", settings)
    monkeypatch.setattr(cli, "Launcher", _Launcher)
    assert cli.main(["ask", "a question"]) == EXIT_START_FAILED
    assert masks == [0o077]
    # A terminal has no window for the vault's question: a waiting change keeps waiting.
    how = seen.pop("how")
    assert seen == {"service_umask": 0o002, "settings": made}
    assert how["vault"] == "later" and set(how) == {"vault", "prepare_model"}
    # A second main() in the same process reads back its own 077; the first mask stays.
    monkeypatch.setattr(os, "umask", lambda mask: 0o077)
    assert cli.main(["ask", "a question"]) == EXIT_START_FAILED
    assert seen["service_umask"] == 0o002
    # Only the group's and others' bits are handed on: under a mask that takes the
    # owner's write bit, the service could not write its own stores.
    monkeypatch.setattr(cli, "_started_umask", None)
    monkeypatch.setattr(os, "umask", lambda mask: 0o227)
    assert cli.main(["ask", "a question"]) == EXIT_START_FAILED
    assert seen["service_umask"] == 0o027


# -- the window's own start, and `harbor ctl` ----------------------------------------------------

@pytest.fixture
def window_start(monkeypatch, tmp_path):
    """cli.start_for_window with nothing real behind it: (start, what happened)."""
    happened, given = [], []
    asset = types.SimpleNamespace(name="m.gguf", size=3_300_000_000)
    lock = types.SimpleNamespace(model_asset=lambda: asset, allowed_urls=lambda: [])
    settings = types.SimpleNamespace(service_owns_engine=False)

    class _Launcher:
        def __init__(self, _settings, say, **how):
            given.append(how)
            self.how = how

        def start(self):
            # As Launcher.start: the model is made ready only once the vault is open.
            if not settings.service_owns_engine:
                self.how["prepare_model"](tmp_path / "m.gguf")
            happened.append("started")

    def fetched(_asset, _dest, *, allowed, progress, waiting):
        happened.append("downloaded")
        progress(1_000_000_000, asset.size)

    monkeypatch.setattr(cli, "settings_from_layout", lambda *a, **kw: settings)
    monkeypatch.setattr(cli, "Launcher", _Launcher)
    monkeypatch.setattr(cli.paths, "model_path", lambda *a: tmp_path / "m.gguf")
    monkeypatch.setattr(cli.fetch, "verified", lambda *a: False)
    monkeypatch.setattr(cli.fetch, "fetch", fetched)
    said = []

    def start(agreed, **more):
        return cli.start_for_window(types.SimpleNamespace(lock=lambda: lock), say, agreed, {}, **more)

    def say(*a):
        said.append(a)
    return types.SimpleNamespace(start=start, happened=happened, said=said, settings=settings, say=say, given=given)


@pytest.mark.parametrize("vault, pending", [(None, None), ("yes", "on"), ("no", "off")])
def test_the_window_passes_on_only_its_own_answer_about_the_vault(window_start, vault, pending):
    window_start.settings.service_owns_engine = True
    window_start.start(False, **({"vault": vault, "vault_pending": pending} if vault else {}))
    (how,) = window_start.given
    assert how.pop("prepare_model") is not None
    assert how == {"vault": vault, "vault_pending": pending, "progress": window_start.say}


def test_opening_the_window_never_starts_the_download_by_itself(window_start):
    with pytest.raises(cli.ModelMissing) as caught:
        window_start.start(False)
    assert window_start.happened == [] and caught.value.download_gb == 3.3
    assert "no model yet" in str(caught.value) and "3.3 GB" in str(caught.value)


def test_after_a_yes_the_window_hears_how_far_the_download_is(window_start):
    window_start.start(True)
    assert window_start.happened == ["downloaded", "started"]
    assert ("Downloading the model, 30% of 3.3 GB", 0.3) in window_start.said


def test_no_model_is_needed_where_the_service_runs_the_engine(window_start):
    window_start.settings.service_owns_engine = True
    window_start.start(False)
    assert window_start.happened == ["started"]


def test_the_layer_library_is_loaded_before_gtk_and_only_for_the_window(entry, monkeypatch):
    from harbor_shell import window
    order = []
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(window, "prepare", lambda layout: order.append("prepare"))
    monkeypatch.setattr(cli, "_has_gtk4", lambda: order.append("gtk") or True)
    monkeypatch.setattr(cli, "_gtk4_load_error", lambda: None)
    monkeypatch.setattr(window, "run", lambda layout, **kw: order.append(kw["hidden"]) or 0)
    assert cli.main(["window", "--hidden"]) == 0
    assert order == ["prepare", "gtk", True]
    order.clear()
    assert cli.main([]) == 0 and order[0] == "prepare"
    for name in ("cmd_ask", "cmd_chat", "cmd_setup", "cmd_doctor", "cmd_ctl"):
        monkeypatch.setattr(cli, name, lambda *a: 0)
    monkeypatch.setattr(cli, "version", lambda layout: "x")
    order.clear()
    for command in (["ask", "q"], ["chat"], ["setup"], ["doctor"], ["version"], ["ctl", "open"]):
        assert cli.main(command) == 0
    assert order == []


def test_ctl_takes_only_its_own_words_and_starts_this_harbor(entry, monkeypatch, capsys, tmp_path):
    from harbor_shell.card import ctl
    sent = []
    monkeypatch.setattr(ctl, "send", lambda what, start: sent.append((what, start)) or 0)
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: object())
    own = tmp_path / "bin" / "harbor"
    own.parent.mkdir()
    own.write_text("")
    monkeypatch.setattr(cli.paths, "layout", lambda: types.SimpleNamespace(packaged=True, root=tmp_path))
    assert cli.main(["ctl", "look"]) == 0
    assert sent == [("look", [str(own), "window"])]
    for words in (["ctl", "what is due?"], ["ctl", "ask", "what is due?"], ["ctl"]):
        with pytest.raises(SystemExit):
            cli.main(words)
    assert len(sent) == 1
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    assert cli.main(["ctl", "open"]) == 1 and "python3-gi" in capsys.readouterr().err


# -- bin/harbor ---------------------------------------------------------------------------------

def _fake_install(tmp_path: Path, script: str) -> Path:
    """A package tree whose shell prints the arguments it was given."""
    root = tmp_path / "install"
    (root / "bin").mkdir(parents=True)
    command = root / "bin" / "harbor"
    command.write_text(script)
    command.chmod(0o755)
    shell = root / "lib" / "harbor" / "shell" / "harbor_shell"
    shell.mkdir(parents=True)
    (shell / "__init__.py").write_text("")
    (shell / "__main__.py").write_text("import json, sys\nprint('shell', json.dumps(sys.argv[1:]))\n")
    return command


def _stub_python(tmp_path: Path) -> Path:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    stub = stubs / "python3"
    stub.write_text('#!/bin/sh\necho "stub $*"\n')
    stub.chmod(0o755)
    return stubs


def _run(command: Path, stubs: Path, *arguments: str) -> subprocess.CompletedProcess:
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(command.parents[2])}
    return subprocess.run([str(command), *arguments], capture_output=True, text=True, env=env, timeout=60)


def _wrapper_tools_refusal() -> str | None:
    for tool in ("readlink", "dirname"):
        if shutil.which(tool, path="/usr/bin:/bin") is None:
            return f"needs {tool}"
    try:
        subprocess.run(["readlink", "-f", "/"], check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "needs readlink -f"
    return None


def test_command_runs_on_the_system_python_before_one_earlier_in_path(tmp_path):
    reason = _wrapper_tools_refusal()
    if reason:
        pytest.skip(reason)
    if not os.access(SYSTEM_PYTHON, os.X_OK):
        pytest.skip(f"needs {SYSTEM_PYTHON}")
    try:
        subprocess.run([SYSTEM_PYTHON, "-I", "-c", "pass"], check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip(f"{SYSTEM_PYTHON} does not run here")
    command = _fake_install(tmp_path, COMMAND.read_text())
    result = _run(command, _stub_python(tmp_path), "window", "two words")
    assert result.returncode == 0, result.stderr
    assert "stub" not in result.stdout
    assert result.stdout.strip() == "shell " + json.dumps(["window", "two words"])


def test_command_falls_back_to_the_first_python_in_path(tmp_path):
    reason = _wrapper_tools_refusal()
    if reason:
        pytest.skip(reason)
    # The same script on a system without /usr/bin/python3.
    absent = str(tmp_path / "absent" / "python3")
    script = COMMAND.read_text()
    for code in (f"[ -x {SYSTEM_PYTHON} ]", f"exec {SYSTEM_PYTHON} "):
        assert script.count(code) == 1
        script = script.replace(code, code.replace(SYSTEM_PYTHON, absent))
    command = _fake_install(tmp_path, script)
    result = _run(command, _stub_python(tmp_path), "chat")
    assert result.returncode == 0, result.stderr
    shell_dir = command.resolve().parents[1] / "lib" / "harbor" / "shell"
    assert result.stdout.startswith("stub -I -c ")
    assert result.stdout.rstrip("\n").endswith(f" {shell_dir} harbor_shell chat")


# -- no model yet, in a terminal ------------------------------------------------------------------

class _Service:
    """The service's answers for a computer with no model: what was asked of it is in `calls`."""

    def __init__(self, *, choice="auto", recommended="small", answers=False):
        self.calls, self.here, self.choice, self.recommended = [], answers, choice, recommended

    def page(self, state=None):
        rows = [{"id": name, "label": f"Model {name}", "size_gb": size} for name, size in (("small", 4.3), ("large", 6.1))]
        return {"choice": {"model": self.choice}, "recommended": {"model": self.recommended} if self.recommended else None,
                "models": rows, "search_model": {"installed": False, "size_gb": 0.6}, "no_local_reason": "Use a cloud provider.",
                "downloads": [{"id": self.calls[-1][1], "state": state, "done_bytes": 5, "total_bytes": 10, "error": ""}] if state else []}

    def request(self, method, path, body=None, *, timeout=30):
        if path == "/engine/linux/download":
            self.calls.append(("download", body["model"]))
            return 200, self.page("downloading")
        self.here = any(call[0] == "download" for call in self.calls)
        return 200, self.page("done" if self.here else None)

    def ask(self, question, session_id=None, on_event=None):
        self.calls.append(("ask", question))
        state = TurnState()
        for event in ([{"type": "delta", "text": "An answer."}, {"type": "done"}] if self.here else
                      [{"type": "error", "message": "The model isn't downloaded yet.", "code": "setup_needed"}, {"type": "done"}]):
            on_event(state, state.apply(event), event)
        return state


def _terminal(monkeypatch, service, typed, tty=True):
    monkeypatch.setattr(cli, "_start", lambda layout: _FakeLauncher([None] * 5))
    monkeypatch.setattr(cli, "Client", lambda address, key: service)
    monkeypatch.setattr(cli.time, "sleep", lambda seconds: None)
    for stream in (sys.stdin, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: tty, raising=False)
    typed = iter(typed)

    def read(prompt=""):
        try:
            return next(typed)
        except StopIteration:
            raise EOFError from None
    monkeypatch.setattr("builtins.input", read)


def test_ask_downloads_the_persons_model_only_after_a_yes(monkeypatch, capsys):
    service = _Service(choice="large")
    _terminal(monkeypatch, service, ["y"])
    assert cli.cmd_ask(object(), "q") == 0
    assert service.calls == [("ask", "q"), ("download", "large"), ("ask", "q")]
    said = capsys.readouterr()
    assert "Download Model large (6.7 GB) now? [y/N]" in said.err and said.out == "An answer.\n"


@pytest.mark.parametrize("typed", [["n"], [""], []])
def test_anything_but_a_yes_downloads_nothing(monkeypatch, capsys, typed):
    service = _Service()
    _terminal(monkeypatch, service, typed)
    assert cli.cmd_ask(object(), "q") == EXIT_ERROR
    assert service.calls == [("ask", "q")] and "Nothing was downloaded" in capsys.readouterr().err


def test_a_script_is_told_what_to_run(monkeypatch, capsys):
    service = _Service()
    _terminal(monkeypatch, service, ["y"], tty=False)
    assert cli.cmd_ask(object(), "q") == EXIT_ERROR
    assert service.calls == [("ask", "q")] and "Run `harbor setup`" in capsys.readouterr().err


def test_a_cloud_provider_is_asked_without_a_word_about_downloads(monkeypatch, capsys):
    service = _Service(answers=True)
    _terminal(monkeypatch, service, ["first"])
    assert cli.cmd_chat(object()) == 0
    assert service.calls == [("ask", "first")] and "model" not in capsys.readouterr().err


def test_chat_goes_on_with_the_question_after_the_download(monkeypatch):
    service = _Service()
    _terminal(monkeypatch, service, ["first", "yes", "second"])
    assert cli.cmd_chat(object()) == 0
    assert service.calls == [("ask", "first"), ("download", "small"), ("ask", "first"), ("ask", "second")]


def test_where_no_model_fits_the_terminal_offers_none(monkeypatch, capsys):
    service = _Service(recommended=None)
    _terminal(monkeypatch, service, ["y"])
    assert cli.cmd_ask(object(), "q") == EXIT_ERROR
    assert service.calls == [("ask", "q")] and "Use a cloud provider." in capsys.readouterr().err


@pytest.mark.parametrize("owned, tty, typed, happened", [
    (True, False, [], ["started"]), (False, False, [], []), (False, True, ["n"], []),
    (False, True, ["y"], ["downloaded", "started"])])
def test_starting_for_the_terminal_never_downloads_unasked(window_start, monkeypatch, owned, tty, typed, happened):
    window_start.settings.service_owns_engine = owned
    _terminal_start = cli._start
    _terminal(monkeypatch, None, typed, tty=tty)
    layout = types.SimpleNamespace(lock=lambda: types.SimpleNamespace(
        model_asset=lambda: types.SimpleNamespace(name="m.gguf", size=3_300_000_000), allowed_urls=lambda: []))
    if happened:
        _terminal_start(layout, {})
    else:
        with pytest.raises(cli.ModelMissing):
            _terminal_start(layout, {})
    assert window_start.happened == happened


def test_doctor_says_whether_screen_readers_can_hear_harbor(monkeypatch, tmp_path, capsys):
    """An information row: Harbor works without it, so it is never counted as missing."""
    monkeypatch.setitem(sys.modules, "harbor_doctor", None)
    environ = {"HOME": str(tmp_path), "HARBOR_HOME": str(tmp_path / ".moe"), "XDG_DATA_DIRS": f":{tmp_path / 'share'}"}

    def row() -> str:
        cli.cmd_doctor(paths.layout(environ), environ)
        return next(line for line in capsys.readouterr().out.splitlines() if "screen readers" in line)
    assert row() == "info    screen readers: cannot hear Harbor: install at-spi2-core"
    services = tmp_path / "share" / "dbus-1" / "services"
    services.mkdir(parents=True)
    (services / "org.a11y.Bus.service").write_text("[D-BUS Service]\n")
    assert row() == "info    screen readers: available"


def test_cli_description_is_harbor_for_linux(capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["--help"])
    assert caught.value.code == 0
    out = capsys.readouterr().out
    assert "Harbor for Linux" in out
    assert "minimum build" not in out


def test_doctor_delegates_to_harbor_doctor_when_importable(entry, monkeypatch):
    seen: list[list[str]] = []
    fake_doctor = types.ModuleType("harbor_doctor")
    fake_doctor.main = lambda argv=None: seen.append(list(argv or [])) or 0
    monkeypatch.setitem(sys.modules, "harbor_doctor", fake_doctor)
    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--brief"]) == 0
    assert cli.main(["doctor", "--json"]) == 0
    assert seen == [[], ["--brief"], ["--json"]]


def test_doctor_falls_back_when_harbor_doctor_is_unavailable(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(sys.modules, "harbor_doctor", None)
    monkeypatch.setattr(cli, "_has_gtk4", lambda: False)
    layout = paths.layout({"HARBOR_ENGINE_DIR": str(tmp_path / "llama")})
    environ = {"HOME": str(tmp_path), "HARBOR_HOME": str(tmp_path / ".moe"), "DISPLAY": ":0"}
    cli.cmd_doctor(layout, environ)
    out = capsys.readouterr().out
    assert f"shell Python: {sys.executable}" in out


def test_cmd_setup_downloads_chat_projector_and_embedding(monkeypatch, tmp_path, capsys):
    layout = paths.layout({"HARBOR_ENGINE_DIR": str(tmp_path / "llama")})
    models_dir = tmp_path / "models"
    environ = {"HARBOR_MODEL_DIR": str(models_dir)}
    fetched: list[tuple[str, Path]] = []

    monkeypatch.setattr(cli.fetch, "verified", lambda dest, asset: False)

    def fake_fetch(asset, dest, *, allowed, progress, waiting):
        assert asset.url in allowed
        fetched.append((asset.name, dest))
        return dest

    monkeypatch.setattr(cli.fetch, "fetch", fake_fetch)
    assert cli.cmd_setup(layout, environ) == 0
    assert fetched == [
        ("gemma-4-E2B_q4_0-it.gguf", models_dir / "gemma-4-E2B_q4_0-it.gguf"),
        ("gemma-4-E2B-it-mmproj.gguf", models_dir / "gemma-4-E2B-it-mmproj.gguf"),
        ("Qwen3-Embedding-0.6B-Q8_0.gguf", models_dir / "Qwen3-Embedding-0.6B-Q8_0.gguf"),
    ]
    out = capsys.readouterr().out
    assert f"Model ready: {models_dir / 'gemma-4-E2B_q4_0-it.gguf'}" in out
    assert f"Asset ready: {models_dir / 'gemma-4-E2B-it-mmproj.gguf'}" in out
    assert f"Asset ready: {models_dir / 'Qwen3-Embedding-0.6B-Q8_0.gguf'}" in out

    # Explicit model selection and --no-embedding
    fetched.clear()
    assert cli.cmd_setup(layout, environ, model_id="gemma-4-E4B-it-qat-q4_0", include_embedding=False) == 0
    assert [name for name, _ in fetched] == [
        "gemma-4-E4B_q4_0-it.gguf",
        "gemma-4-E4B-it-mmproj.gguf",
    ]
    capsys.readouterr()

    # Unknown model fails cleanly with exit code 1
    assert cli.cmd_setup(layout, environ, model_id="does-not-exist") == 1
    assert "Setup failed:" in capsys.readouterr().err


def test_main_setup_passes_model_and_no_embedding_flags(entry, monkeypatch):
    calls: list[tuple] = []

    def fake_setup(layout, environ=os.environ, *, model_id=None, include_embedding=True):
        calls.append((model_id, include_embedding))
        return 0

    monkeypatch.setattr(cli, "cmd_setup", fake_setup)
    assert cli.main(["setup"]) == 0
    assert cli.main(["setup", "--model", "gemma-4-E4B-it-qat-q4_0", "--no-embedding"]) == 0
    assert calls == [(None, True), ("gemma-4-E4B-it-qat-q4_0", False)]

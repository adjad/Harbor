"""`harbor` on Linux: terminal chat, one-shot questions, the window, setup and doctor.

Exit codes for `ask` and `chat`: 0 answer, 1 empty answer, 2 error event, 3 stream
ended early, 4 the engine or the service failed to start (the last lines of the
failing child's log are printed).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import signal
import sys
from pathlib import Path

from . import fetch, paths
from .client import EXIT_START_FAILED, Client, TurnState
from .launcher import LaunchError, Launcher, settings_from_layout
from .lock import LockError

# Shared libraries llama-server loads from the system (read from its ELF NEEDED list).
ENGINE_SYSTEM_LIBRARIES = ("libstdc++.so.6", "libgcc_s.so.1", "libgomp.so.1", "libssl.so.3", "libcrypto.so.3")
_LIBRARY_DIRS = ("/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
                 "/usr/lib/aarch64-linux-gnu", "/lib64", "/usr/lib64", "/lib", "/usr/lib")


def _err(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def version(layout: paths.Layout) -> str:
    if layout.packaged:
        # Beside backend/, where the service itself looks (service/diagnostics.py).
        info = layout.backend_root.parent / "build-info.json"
    else:
        info = layout.root / "build-support" / "toolchain.json"
    try:
        return str(json.loads(info.read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError):
        return "unknown"


def ensure_model(layout: paths.Layout, environ=os.environ, say=_err) -> Path:
    """Download the pinned model if it is not already in place and verified."""
    lock = layout.lock()
    asset = lock.model_asset()
    dest = paths.model_path(lock, environ)
    if fetch.verified(dest, asset):
        return dest
    say(f"Downloading the model ({asset.size / 1e9:.1f} GB) to {dest.parent} …")
    last = [-1]

    def progress(done: int, total: int) -> None:
        percent = done * 100 // total
        if percent != last[0] and sys.stderr.isatty():
            last[0] = percent
            print(f"\r  {percent:3d}%", end="", file=sys.stderr, flush=True)
    fetch.fetch(asset, dest, allowed=lock.allowed_urls(), progress=progress,
                waiting=lambda: say("Another Harbor is already downloading the model. "
                                    "Waiting for it to finish …"))
    if sys.stderr.isatty():
        print(file=sys.stderr)
    say("Model verified.")
    return dest


def _start(layout: paths.Layout, environ=os.environ, say=_err) -> Launcher:
    ensure_model(layout, environ, say)
    launcher = Launcher(settings_from_layout(layout, environ), say=say)
    launcher.start()
    return launcher


def _report_launch_failure(error: LaunchError) -> int:
    _err(f"Harbor could not start: {error}")
    tail = error.tail()
    if tail:
        _err(f"--- last lines of {error.log} ---")
        _err(tail.rstrip("\n"))
    return EXIT_START_FAILED


def _print_turn_status(state: TurnState, change, _event) -> None:
    if change == "status" and state.status:
        _err(f"[{state.status}]")


def cmd_ask(layout: paths.Layout, question: str) -> int:
    try:
        launcher = _start(layout)
    except LaunchError as error:
        return _report_launch_failure(error)
    try:
        state = Client(launcher.service_port, launcher.app_key).ask(question, on_event=_print_turn_status)
    finally:
        launcher.stop()
    return _finish_turn(state, already_printed=False)


def _finish_turn(state: TurnState, *, already_printed: bool) -> int:
    if state.error is not None:
        _err(f"Error: {state.error}" + (f" ({state.error_detail})" if state.error_detail else ""))
    elif not state.finished:
        _err("The answer was cut off: the service closed the stream early. " + state.status)
    elif not already_printed:
        print(state.answer.strip(), flush=True)
    code = state.exit_code()
    if code == 1:
        _err("The model returned an empty answer.")
    return code


def cmd_chat(layout: paths.Layout) -> int:
    try:
        launcher = _start(layout)
    except LaunchError as error:
        return _report_launch_failure(error)
    client = Client(launcher.service_port, launcher.app_key)
    session, code = None, 0
    stream = sys.stdout.isatty()
    _err("Harbor is ready. Ask a question; an empty line or Ctrl-D quits.")
    try:
        while True:
            try:
                question = input("you> ").strip()
            except EOFError:
                print()
                break
            if not question or question in ("exit", "quit"):
                break

            shown = {"deltas": 0}

            def on_event(state: TurnState, change, event) -> None:
                if change == "answer" and stream:
                    if event.get("type") == "clear_answer":
                        # Text before a tool call was not the answer: start a fresh line.
                        if shown["deltas"]:
                            print(flush=True)
                        shown["deltas"] = 0
                    else:
                        if not shown["deltas"]:
                            print("harbor> ", end="")
                        print(event.get("text", ""), end="", flush=True)
                        shown["deltas"] += 1
                else:
                    _print_turn_status(state, change, event)

            state = client.ask(question, session_id=session, on_event=on_event)
            if stream and state.answer:
                print(flush=True)
            elif state.answer and state.error is None:
                print(f"harbor> {state.answer.strip()}", flush=True)
            session = state.session_id or session
            code = _finish_turn(state, already_printed=True)
    finally:
        launcher.stop()
    return code


def cmd_setup(layout: paths.Layout) -> int:
    try:
        path = ensure_model(layout)
    except (fetch.FetchError, LockError, OSError) as error:
        _err(f"Setup failed: {error}")
        return 1
    print(f"Model ready: {path}")
    return 0


def _find_library(name: str) -> str | None:
    for directory in _LIBRARY_DIRS:
        candidate = Path(directory) / name
        if candidate.exists():
            return str(candidate)
    return None


def _has_display(environ=os.environ) -> bool:
    return bool(environ.get("WAYLAND_DISPLAY") or environ.get("DISPLAY"))


def _has_gtk4() -> bool:
    """PyGObject and the GTK 4 typelib; `gi` is imported here, not at module load."""
    if importlib.util.find_spec("gi") is None:
        return False
    try:
        import gi
        gi.require_version("Gtk", "4.0")
    except (ImportError, ValueError):
        return False
    return True


def _gtk4_load_error() -> str | None:
    """Why GTK 4 will not load, or None. require_version only finds the Gtk typelib; the
    import loads it and the typelibs it needs (Gdk, Gsk, Pango), any of which can be missing."""
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401
    except (ImportError, ValueError) as error:
        return str(error)
    return None


def gui_available(environ=os.environ) -> bool:
    return _has_display(environ) and _has_gtk4()


def _window_missing(environ=os.environ) -> str | None:
    """What keeps the window from opening, as doctor words it; None when nothing does."""
    if not _has_gtk4():
        # Name the Python: the packages may be installed for another one than this.
        return f"PyGObject with GTK 4 is missing for {sys.executable} (python3-gi gir1.2-gtk-4.0)"
    if not _has_display(environ):
        return "no display (DISPLAY or WAYLAND_DISPLAY is not set)"
    return None


def cmd_doctor(layout: paths.Layout, environ=os.environ) -> int:
    problems = 0

    def line(ok: bool | None, label: str, detail: str = "") -> None:
        nonlocal problems
        mark = {True: "ok     ", False: "MISSING", None: "info   "}[ok]
        if ok is False:
            problems += 1
        print(f"{mark} {label}" + (f": {detail}" if detail else ""))

    line(None, "Harbor", f"{version(layout)} ({'package' if layout.packaged else 'source checkout'} at {layout.root})")
    line(None, "shell Python", sys.executable)
    line(None, "data", str(paths.data_root(environ)) + (" (the real ~/.moe)" if paths.is_real_data_root(environ) else ""))
    try:
        lock = layout.lock()
        line(True, "engine.lock.json", str(layout.lock_path))
    except LockError as error:
        line(False, "engine.lock.json", str(error))
        lock = None
    engine_hint = "" if layout.packaged or environ.get("HARBOR_ENGINE_DIR") else \
        " (in a source checkout, set HARBOR_ENGINE_DIR to an unpacked llama.cpp release directory)"
    line(layout.engine_server.is_file(), "llama-server", str(layout.engine_server) + engine_hint)
    for name in ENGINE_SYSTEM_LIBRARIES:
        found = _find_library(name)
        line(found is not None, f"system library {name}", found or "install it with your package manager")
    line(layout.python.is_file(), "service Python", str(layout.python))
    if layout.site_packages is not None:
        line(layout.site_packages.is_dir(), "service packages", str(layout.site_packages))
    if lock is not None:
        model = paths.model_path(lock, environ)
        asset = lock.model_asset()
        if fetch.verified(model, asset):
            line(True, "model", f"{model} ({lock.model_id})")
        elif model.exists():
            line(False, "model", f"{model} does not match the pinned size or SHA-256; run `harbor setup`")
        else:
            line(False, "model", f"not downloaded; run `harbor setup` ({asset.size / 1e9:.1f} GB)")
    try:
        line(True, "runtime directory", str(paths.runtime_dir(environ)))
    except (OSError, paths.PathError) as error:
        line(False, "runtime directory", str(error))
    missing = _window_missing(environ)
    line(None, "window", f"not available: {missing}" if missing else "available")
    return 0 if problems == 0 else 1


def _sigterm_to_exit(*_):
    raise SystemExit(143)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harbor", description="Harbor for Linux (minimum build).")
    sub = parser.add_subparsers(dest="command")
    ask = sub.add_parser("ask", help="ask one question and print the answer")
    ask.add_argument("question")
    sub.add_parser("chat", help="chat in the terminal")
    window = sub.add_parser("window", help="open the Harbor window")
    window.add_argument("--self-test", metavar="QUESTION",
                        help="ask QUESTION through the window's Send path, print the answer and exit")
    window.add_argument("--timeout", type=float, default=1800, help=argparse.SUPPRESS)
    sub.add_parser("setup", help="download the model")
    sub.add_parser("doctor", help="show what is installed and what is missing")
    sub.add_parser("version", help="print the version")
    args = parser.parse_args(argv)

    signal.signal(signal.SIGTERM, _sigterm_to_exit)
    # Everything the launcher creates is private; mkdir(mode=) alone leaves parents (~/.moe) group-writable under umask 002.
    os.umask(0o077)
    try:
        layout = paths.layout()
    except paths.PathError as error:
        _err(str(error))
        return EXIT_START_FAILED

    command = args.command
    if command is None:
        command = "window" if gui_available() else "chat"
    try:
        if command == "version":
            print(version(layout))
            return 0
        if command == "doctor":
            return cmd_doctor(layout)
        if command == "setup":
            return cmd_setup(layout)
        if command == "ask":
            return cmd_ask(layout, args.question)
        if command == "chat":
            return cmd_chat(layout)
        if command == "window":
            # The menu entry runs `harbor window`; without GTK 4 or a display, say why
            # rather than end in a traceback nobody sees.
            missing = _window_missing()
            if missing:
                _err(f"Harbor cannot open the window: {missing}. `harbor chat` works in a terminal.")
                return EXIT_START_FAILED
            error = _gtk4_load_error()
            if error:
                _err(f"Harbor cannot open the window: GTK 4 could not be loaded for {sys.executable} "
                     f"({error}). `harbor chat` works in a terminal.")
                return EXIT_START_FAILED
            from . import window
            return window.run(layout, self_test=getattr(args, "self_test", None),
                              timeout=getattr(args, "timeout", 1800))
    except (fetch.FetchError, LockError, paths.PathError, OSError) as error:
        _err(f"Harbor could not start: {error}")
        return EXIT_START_FAILED
    except KeyboardInterrupt:
        return 130
    parser.error(f"unknown command {command}")
    return 2

"""`harbor` on Linux: terminal chat, one-shot questions, the window, setup and doctor.

Exit codes for `ask` and `chat`: 0 answer, 1 empty answer, 2 error event, 3 stream
ended early, 4 the engine or the service failed to start (the last lines of the
failing child's log are printed). When the engine or the service dies during a
question, the code is still that question's (2 or 3); what stopped, why, and the last
lines of its log are printed too.
"""
from __future__ import annotations

import argparse
import getpass
import importlib.util
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Callable

from . import fetch, paths
from .card import ctl
from .client import EXIT_START_FAILED, Client, TurnState
from .launcher import LaunchError, Launcher, VaultLocked, settings_from_layout
from .lock import LockError

# Shared libraries llama-server loads from the system (read from its ELF NEEDED list).
ENGINE_SYSTEM_LIBRARIES = ("libstdc++.so.6", "libgcc_s.so.1", "libgomp.so.1", "libssl.so.3", "libcrypto.so.3")
_LIBRARY_DIRS = ("/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu", "/lib/aarch64-linux-gnu",
                 "/usr/lib/aarch64-linux-gnu", "/lib64", "/usr/lib64", "/lib", "/usr/lib")
# The umask `harbor` was started with. main() replaces it with 077 for the launcher's own
# files and records it here; the service is started with it again (see main).
_started_umask: int | None = None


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


class ModelMissing(LaunchError):
    """The model is not here, and nobody has agreed to download it."""

    def __init__(self, gigabytes: float):
        super().__init__(f"Harbor has no model yet, so it can't answer. The download is {gigabytes:.1f} GB.")
        self.download_gb = gigabytes


def _ensure_asset(asset, dest: Path, *, allowed, say=_err,
                  watch: Callable[[float], None] | None = None, label: str = "the model") -> Path:
    if fetch.verified(dest, asset):
        return dest
    say(f"Downloading {label} ({asset.size / 1e9:.1f} GB) to {dest.parent} …")
    last = [-1]

    def progress(done: int, total: int) -> None:
        if watch is not None:
            watch(done / total)
            return
        percent = done * 100 // total
        if percent != last[0] and sys.stderr.isatty():
            last[0] = percent
            print(f"\r  {percent:3d}%", end="", file=sys.stderr, flush=True)
    fetch.fetch(asset, dest, allowed=allowed, progress=progress,
                waiting=lambda: say(f"Another Harbor is already downloading {label}. "
                                    "Waiting for it to finish …"))
    if sys.stderr.isatty():
        print(file=sys.stderr)
    say("Model verified." if label == "the model" else f"{label} verified.")
    return dest


def ensure_model(layout: paths.Layout, environ=os.environ, say=_err,
                 watch: Callable[[float], None] | None = None, *, dest: Path | None = None) -> Path:
    """Download the pinned model to `dest` (by default where the settings say) if it is not
    already in place and verified. `watch` is told after every piece how much is done, 0 to 1;
    raising from it stops the download, which continues from there the next time."""
    lock = layout.lock()
    asset = lock.model_asset()
    dest = dest or paths.model_path(lock, environ)
    return _ensure_asset(asset, dest, allowed=lock.allowed_urls(), say=say, watch=watch, label="the model")


def ensure_setup_assets(layout: paths.Layout, environ=os.environ, say=_err,
                        watch: Callable[[float], None] | None = None, *,
                        model_id: str | None = None, include_embedding: bool = True) -> list[Path]:
    """Download and verify the full local asset set for `model_id` (default: first pinned model):
    the chat GGUF, its vision projector (mmproj) and the embedding model."""
    lock = layout.lock()
    assets = lock.setup_assets(model_id, include_embedding=include_embedding) if hasattr(lock, "setup_assets") else (
        lock.model_asset(),)
    folder = paths.model_dir(environ)
    allowed = lock.allowed_urls()
    ready: list[Path] = []
    for index, asset in enumerate(assets):
        dest = folder / asset.name
        label = "the model" if index == 0 else asset.name
        ready.append(_ensure_asset(asset, dest, allowed=allowed, say=say, watch=watch, label=label))
    return ready


def _agreed(name: str, gigabytes: float) -> bool:
    """Ask before a download of gigabytes. In a script there is nobody to ask, so it says what
    to run and the answer is no."""
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        _err(f"Harbor has no model yet. Run `harbor setup` to download one ({gigabytes:.1f} GB), or connect "
             "a cloud provider in Harbor's Settings. Then ask again.")
        return False
    print(f"Harbor has no model yet. Download {name} ({gigabytes:.1f} GB) now? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        yes = input().strip().lower() in ("y", "yes")
    except EOFError:
        yes = False
    if not yes:
        _err("Nothing was downloaded. `harbor setup` does it later, or connect a cloud provider in Harbor's Settings.")
    return yes


def _start(layout: paths.Layout, environ=os.environ, say=_err) -> Launcher:
    """Where the service runs the engine itself it starts without a model: whether one is
    needed shows with the first question (_ask), since a cloud provider may answer."""
    settings = settings_from_layout(layout, environ, service_umask=_started_umask)

    def prepare_model(dest: Path) -> None:
        """Once the vault is open (Launcher.start): the model's folder may be inside it."""
        asset = layout.lock().model_asset()
        if not fetch.verified(dest, asset) and not _agreed("the model", asset.size / 1e9):
            raise ModelMissing(asset.size / 1e9)
        ensure_model(layout, environ, say, dest=dest)
    # A terminal has no window to ask the vault's question in: it keeps waiting (VAULT_WAITING).
    # A locked vault is asked about here, in the terminal: UNLOCK_TRIES times, each one tried.
    unlock, tries = None, 0
    try:
        while True:
            launcher = Launcher(settings, say=say, vault="later", prepare_model=prepare_model)
            try:
                launcher.start(**({} if unlock is None else {"unlock": unlock}))
                return launcher
            except VaultLocked as locked:
                unlock = None
                if tries == UNLOCK_TRIES:
                    raise LaunchError(TOO_MANY_TRIES) from None
                unlock = _typed_unlock(locked, say)
                if unlock is None:
                    raise
                tries += 1
    finally:
        unlock = None


UNLOCK_TRIES = 3
TOO_MANY_TRIES = "Harbor's vault is still locked. Start Harbor again to try once more."
_ASK = {"passphrase": "Your password file's passphrase: ", "recovery": "Harbor's recovery key: "}


def _typed_unlock(locked: VaultLocked, say=_err) -> tuple | None:
    """In a terminal, ask for what the vault needs without showing it as it is typed, and give
    the unlock for the next start; None where nothing can be asked (no terminal, or the keyring,
    which the desktop unlocks). The value never goes to `say`, an error or a log."""
    needs = locked.vault_locked["needs"]
    if needs not in _ASK or not (sys.stdin.isatty() and sys.stderr.isatty()):
        return None
    say(str(locked))
    try:
        first = getpass.getpass(_ASK[needs])
        if needs == "passphrase":
            return ("passphrase", first) if first.strip() else None
        second = getpass.getpass(_ASK["passphrase"]) if locked.vault_locked["passphrase_too"] else None
        return ("recovery", first, second) if first.strip() else None
    except (EOFError, KeyboardInterrupt):
        return None


def _download_model(client: Client) -> bool:
    """Offer the model this computer should have, the person's own choice first, and wait for
    it. False: there is still none."""
    status, page = client.request("GET", "/engine/linux", timeout=120)      # it may list the graphics cards first
    if status != 200 or not isinstance(page, dict):
        _err("Harbor has no model yet. Run `harbor setup` to download one.")
        return False
    chosen = page["choice"]["model"] if page["choice"]["model"] != "auto" else (page["recommended"] or {}).get("model")
    model = next((row for row in page["models"] if row["id"] == chosen), None)
    if model is None:
        _err(page.get("no_local_reason") or "Connect a cloud provider in Harbor's Settings.")
        return False
    search = page["search_model"]
    if not _agreed(model["label"], model["size_gb"] + (0 if search["installed"] else search["size_gb"])):
        return False
    status, page = client.request("POST", "/engine/linux/download", {"model": chosen}, timeout=120)
    try:
        while status == 200 and isinstance(page, dict):
            job = next((job for job in page["downloads"] if job["id"] == chosen), None)
            if job is None or job["state"] in ("done", "failed", "cancelled"):
                break
            print(f"\r  {job['done_bytes'] * 100 // max(1, job['total_bytes']):3d}%", end="", file=sys.stderr, flush=True)
            time.sleep(1)
            status, page = client.request("GET", "/engine/linux", timeout=120)
        else:
            job = None
    except KeyboardInterrupt:
        client.request("POST", "/engine/linux/download/stop", {"id": chosen}, timeout=120)
        _err("\nStopped. The next download carries on from here.")
        raise
    _err("")
    if job is None or job["state"] != "done":
        _err((job or {}).get("error") or "The download didn't finish. Try again.")
        return False
    return True


def _ask(client: Client, question: str, on_event, **session) -> TurnState:
    """One turn. If it fails only because no model is here, offer the download and ask again."""
    missing = []

    def watch(state: TurnState, change, event) -> None:
        if change == "error" and event.get("code") == "setup_needed":
            missing.append(True)
        on_event(state, change, event)
    state = client.ask(question, on_event=watch, **session)
    if missing and _download_model(client):
        return client.ask(question, on_event=on_event, **session)
    return state


def start_for_window(layout: paths.Layout, say: Callable[..., None], agreed: bool, environ=os.environ, *,
                     vault: str | None = None, vault_pending: str | None = None,
                     unlock: tuple | None = None) -> Launcher:
    """As `_start`, but opening a window is not a yes to a download of gigabytes: without
    `agreed` a missing model raises ModelMissing. Where the service runs the engine itself it
    starts without one, and Harbor's setup offers the download.

    A turn-on or turn-off of the vault that waits raises VaultQuestion, with `vault_question`
    for the window to show; `vault` is the person's answer, "yes" or "no", from its two buttons
    only, with `vault_pending`, the "pending" of the question it answers: when another change
    waits by then, VaultQuestion asks again. A move's progress goes to `say(line, part)`.

    A vault that needs something typed raises VaultLocked, with `vault_locked`; `unlock` is what
    the card's unlock box gives for this one start, ("passphrase", text) or ("recovery", key,
    passphrase or None). It may come with a vault answer: Harbor's password file is locked
    again for every run of the vault helper, so a turn-on needs its passphrase too."""
    settings = settings_from_layout(layout, environ, service_umask=_started_umask)

    def prepare_model(dest: Path) -> None:
        """Once the vault is open (Launcher.start): the model's folder may be inside it."""
        asset = layout.lock().model_asset()
        if not agreed and not fetch.verified(dest, asset):
            raise ModelMissing(asset.size / 1e9)
        ensure_model(layout, environ, say, lambda part: say(
            f"Downloading the model, {int(part * 100)}% of {asset.size / 1e9:.1f} GB", int(part * 100) / 100),
            dest=dest)
    launcher = Launcher(settings, say=say, vault=vault, vault_pending=vault_pending, progress=say,
                        prepare_model=prepare_model)
    try:
        launcher.start(**({} if unlock is None else {"unlock": unlock}))
    finally:
        unlock = None
    return launcher


def _print_log_tail(error: LaunchError) -> None:
    tail = error.tail()
    if tail:
        _err(f"--- last lines of {error.log} ---")
        _err(tail.rstrip("\n"))


def _report_launch_failure(error: LaunchError) -> int:
    _err(f"Harbor could not start: {error}")
    _print_log_tail(error)
    return EXIT_START_FAILED


def _child_stopped(launcher: Launcher, state: TurnState) -> bool:
    """After a turn that failed or was cut off: has the engine or the service died? If
    so, say which, why, and show the end of its log. The turn's own error line only
    says what the caller saw (a closed stream, an engine that does not answer)."""
    if state.error is None and state.finished:
        return False
    # A child's connections close a moment before it can be seen to have exited. A
    # dropped stream gets a second for that. An error the service sent proves the
    # service was alive; only the engine may be on its way out, so a short look is
    # enough and an ordinary error is not held up.
    exited = launcher.exited(wait=1 if state.error is None else 0.2)
    if exited is None:
        return False
    _err(f"{exited}. Start Harbor again.")
    _print_log_tail(exited)
    return True


def _print_turn_status(state: TurnState, change, _event) -> None:
    if change == "status" and state.status:
        _err(f"[{state.status}]")


def cmd_ask(layout: paths.Layout, question: str) -> int:
    try:
        launcher = _start(layout)
    except LaunchError as error:
        return _report_launch_failure(error)
    try:
        state = _ask(Client(launcher.service_address, launcher.app_key), question, _print_turn_status)
        code = _finish_turn(state, already_printed=False)
        _child_stopped(launcher, state)     # before stop(): after it both have exited
    finally:
        launcher.stop()
    return code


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
    client = Client(launcher.service_address, launcher.app_key)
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

            state = _ask(client, question, on_event, session_id=session)
            if stream and state.answer:
                print(flush=True)
            elif state.answer and state.error is None:
                print(f"harbor> {state.answer.strip()}", flush=True)
            session = state.session_id or session
            code = _finish_turn(state, already_printed=True)
            if _child_stopped(launcher, state):
                # No later question could be answered. Leaving stops the other child
                # too, so the model's memory is freed rather than held by a dead chat.
                break
    finally:
        launcher.stop()
    return code


def cmd_setup(layout: paths.Layout, environ=os.environ, *,
              model_id: str | None = None, include_embedding: bool = True) -> int:
    try:
        ready = ensure_setup_assets(layout, environ, model_id=model_id, include_embedding=include_embedding)
    except (fetch.FetchError, LockError, OSError) as error:
        _err(f"Setup failed: {error}")
        return 1
    print(f"Model ready: {ready[0]}")
    for extra in ready[1:]:
        print(f"Asset ready: {extra}")
    return 0


def cmd_ctl(layout: paths.Layout, what: str) -> int:
    if importlib.util.find_spec("gi") is None:
        _err(f"Harbor cannot be reached: PyGObject is missing for {sys.executable} (python3-gi).")
        return 1
    from .card import autostart
    own = layout.root / "bin" / "harbor"
    return ctl.send(what, [str(own) if layout.packaged and own.exists() else autostart.command(), "window"])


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


def _screen_reader_bus(environ=os.environ) -> bool:
    """Whether the desktop can start the bus screen readers use (org.a11y.Bus)."""
    folders = (environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    return any(os.path.isfile(os.path.join(folder, "dbus-1/services/org.a11y.Bus.service"))
               for folder in folders if folder)


def _load_doctor_main():
    import harbor_doctor
    main_fn = getattr(harbor_doctor, "main", None)
    if callable(main_fn):
        return main_fn
    from harbor_doctor import __main__ as doctor_main
    return doctor_main.main


def _harbor_doctor_main(layout: paths.Layout | None = None):
    """Return `harbor_doctor` main entry point when importable, else None."""
    try:
        return _load_doctor_main()
    except ImportError:
        pass
    if "harbor_doctor" in sys.modules:
        return None
    # Source checkout (`PYTHONPATH=linux python3 -m harbor_shell doctor`): harbor_doctor
    # lives in linux/doctor/ rather than beside harbor_shell/ as in a packaged install.
    candidates = [Path(__file__).resolve().parent.parent / "doctor"]
    if layout is not None and not getattr(layout, "packaged", False) and hasattr(layout, "root"):
        candidates.append(Path(layout.root) / "linux" / "doctor")
    for folder in candidates:
        if (folder / "harbor_doctor").is_dir():
            folder_str = str(folder)
            if folder_str not in sys.path:
                sys.path.insert(0, folder_str)
            try:
                return _load_doctor_main()
            except ImportError:
                return None
    return None


def _cmd_doctor_fallback(layout: paths.Layout, environ=os.environ) -> int:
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
    line(None, "screen readers", "available" if _screen_reader_bus(environ) else
         "cannot hear Harbor: install at-spi2-core")
    return 0 if problems == 0 else 1


def cmd_doctor(layout: paths.Layout, environ=os.environ, argv: list[str] | None = None) -> int:
    doctor_main = _harbor_doctor_main(layout)
    if doctor_main is not None:
        args_list = list(argv) if argv is not None else []
        return doctor_main(args_list) if environ is os.environ else doctor_main(args_list, environ)
    if argv:
        fallback_parser = argparse.ArgumentParser(prog="harbor doctor",
                                                  description="Show what is installed and what is missing.")
        fallback_parser.parse_args(argv)
    return _cmd_doctor_fallback(layout, environ)


def _sigterm_to_exit(*_):
    raise SystemExit(143)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harbor", description="Harbor for Linux")
    sub = parser.add_subparsers(dest="command")
    ask = sub.add_parser("ask", help="ask one question and print the answer")
    ask.add_argument("question")
    sub.add_parser("chat", help="chat in the terminal")
    window = sub.add_parser("window", help="open the Harbor window")
    window.add_argument("--self-test", metavar="QUESTION",
                        help="ask QUESTION through the window's Send path, print the answer and exit")
    window.add_argument("--hidden", action="store_true",
                        help="start Harbor without opening it, as at login")
    window.add_argument("--timeout", type=float, default=1800, help=argparse.SUPPRESS)
    # Fixed words only: other programs can read what is on a command line.
    control = sub.add_parser("ctl", help="tell the running Harbor what to do, for your own shortcuts")
    control.add_argument("what", choices=sorted(ctl.COMMANDS), metavar="COMMAND",
                         help="; ".join(f"{name}: {does}" for name, does in ctl.COMMANDS.items()))
    setup = sub.add_parser("setup", help="download the local model, vision projector and embedding model")
    setup.add_argument("--model", default=None, help="model id from engine.lock.json (default: base model)")
    setup.add_argument("--no-embedding", action="store_true", help="skip the Qwen3 embedding model")
    sub.add_parser("doctor", help="show what is installed and what is missing", add_help=False)
    sub.add_parser("version", help="print the version")
    args, extra = parser.parse_known_args(argv)
    if extra and args.command != "doctor":
        parser.parse_args(argv)

    signal.signal(signal.SIGTERM, _sigterm_to_exit)
    # Everything the launcher creates is private; mkdir(mode=) alone leaves parents (~/.moe) group-writable under umask 002.
    # The service gets the old mask back (_start): a file it saves for the user keeps the
    # permissions the user's own programs would give it, and its own stores set their modes.
    global _started_umask
    previous = os.umask(0o077)
    if _started_umask is None:      # a second main() in one process would read back 077
        # Group and others only: the service's own stores need the owner's bits, as
        # they had under 077, whatever stricter mask the user's shell has.
        _started_umask = previous & 0o077
    try:
        layout = paths.layout()
    except paths.PathError as error:
        _err(str(error))
        return EXIT_START_FAILED

    command = args.command
    if command in (None, "window") and _has_display():
        # Before the checks below import `gi`: see surface/layer.py.
        from . import window as card_window
        card_window.prepare(layout)
    if command is None:
        command = "window" if gui_available() else "chat"
    try:
        if command == "version":
            print(version(layout))
            return 0
        if command == "doctor":
            return cmd_doctor(layout, os.environ, extra) if extra else cmd_doctor(layout)
        if command == "setup":
            if args.model is None and not args.no_embedding:
                return cmd_setup(layout)
            return cmd_setup(layout, model_id=args.model, include_embedding=not args.no_embedding)
        if command == "ctl":
            return cmd_ctl(layout, args.what)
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
                              timeout=getattr(args, "timeout", 1800), hidden=getattr(args, "hidden", False))
    except (fetch.FetchError, LockError, paths.PathError, OSError) as error:
        _err(f"Harbor could not start: {error}")
        return EXIT_START_FAILED
    except KeyboardInterrupt:
        return 130
    parser.error(f"unknown command {command}")
    return 2

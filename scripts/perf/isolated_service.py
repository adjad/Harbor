"""Run Harbor's service for the perf harness, walled off from the person's own Harbor.

- HOME and HARBOR_HOME point into a throwaway folder; the real ~/.moe is never read.
- The engine is the perf stub (scripts/perf/stub_engine.py) on its own port, named in
  that folder's config.yaml, so no model is loaded and the user's oMLX is never asked.
- Keychain reads, the oMLX CLI, osascript, open, say, shortcuts, launchctl, apps and any
  shell are refused in this process (by path or by name), so no secret is read and
  nothing outside the folder is started.
- Ports a real Harbor or oMLX may use (8000, 8765, 8766) are refused.

    python scripts/perf/isolated_service.py --home /tmp/x --port 8775 --engine-port 8779
"""
from __future__ import annotations

import argparse
import os
import pwd
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FORBIDDEN_PORTS = (8000, 8765, 8766)
# Programs that read a secret, reach the user's engine, or act outside the folder: matched
# by full path or by name, and a shell is refused outright (run_shell, `sh -c ...`), so
# nothing reaches one of these through it.
REFUSED_PROGRAMS = frozenset({"security", "omlx-cli", "osascript", "open", "launchctl", "say", "shortcuts",
                              "sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "env", "xargs"})
REFUSED_PREFIXES = ("/Applications/",)


def _refused(args, shell: bool) -> str | None:
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [args]
    words = [os.fsdecode(a) for a in (args or [])]
    if not words:
        return None
    first = words[0].split()[0] if shell and words[0].split() else words[0]
    if shell or os.path.basename(first) in REFUSED_PROGRAMS or first.startswith(REFUSED_PREFIXES):
        return first
    return None


def _guard_subprocesses() -> None:
    """Refuse the programs above in this process (and asyncio's subprocesses, which
    go through Popen). A refused program looks missing, which every caller handles."""
    original = subprocess.Popen.__init__

    def guarded(self, args, *a, **kw):
        if (first := _refused(args, bool(kw.get("shell")))) is not None:
            print(f"[perf-guard] refused subprocess {first!r}", file=sys.stderr, flush=True)
            raise FileNotFoundError(2, "refused by the perf harness", first)
        return original(self, args, *a, **kw)

    subprocess.Popen.__init__ = guarded


def _trust_stub_engine(engine_port: int) -> None:
    """Let the service talk to the perf stub. Harbor checks who answers on an engine
    port (oMLX.app, or its own engine) before it sends a byte, and the stub is neither.
    Only connections to the stub's port skip that check, and only in this process; so
    the measured model calls leave out that check's own cost."""
    import httpcore
    from service.inference import attributed_transport as at

    original = at.CredentialTransport.__init__

    def init(self, base_url, key, **kw):
        original(self, base_url, key, **kw)
        if self.origin.port == engine_port and self.origin.host in ("127.0.0.1", "localhost"):
            self.backend = None
            self.pool = httpcore.AsyncConnectionPool(retries=0, max_connections=10,
                                                     max_keepalive_connections=0)

    at.CredentialTransport.__init__ = init


def _write_model_settings(home: Path) -> None:
    """Give every model in the packaged roster a 32k window in the stand-in oMLX settings
    under the throwaway HOME, as an installed oMLX would, so tool turns run."""
    import json

    import yaml
    roles = (yaml.safe_load((ROOT / "service/config/models.yaml").read_text()) or {}).get("roles") or {}
    path = home / ".omlx" / "model_settings.json"
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    models = {m: {"max_context_window": 32768} for m in set(roles.values()) if isinstance(m, str)}
    path.write_text(json.dumps({"models": models}), encoding="utf-8")


def prepare_home(home: Path, engine_port: int) -> dict[str, str]:
    home = home.resolve()
    real = Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()     # not $HOME: the harness sets it
    if home == real or (real / ".moe") in (home, *home.parents) or home in real.parents:
        raise SystemExit("The perf home must be a throwaway folder, never the real home or ~/.moe.")
    moe = home / ".moe"
    moe.mkdir(parents=True, exist_ok=True)
    cfg = moe / "config.yaml"
    if not cfg.exists():
        cfg.write_text(f'omlx:\n  base_url: "http://127.0.0.1:{engine_port}"\n', encoding="utf-8")
    _write_model_settings(home)
    return {
        "HOME": str(home),
        "HARBOR_HOME": str(moe),
        "HARBOR_ENGINE_MODE": "external",
        "HARBOR_KEYCHAIN_LEGACY": "off",
        "HARBOR_GOOGLE_KEYCHAIN": "off",
        "PYTHONDONTWRITEBYTECODE": os.environ.get("PYTHONDONTWRITEBYTECODE", ""),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8775)
    parser.add_argument("--engine-port", type=int, default=8779)
    args = parser.parse_args()
    if args.port in FORBIDDEN_PORTS or args.engine_port in FORBIDDEN_PORTS:
        raise SystemExit("The perf service never takes a port a real Harbor or oMLX may use.")
    env = prepare_home(args.home, args.engine_port)
    for key, value in env.items():
        if value:
            os.environ[key] = value
    for key in ("HARBOR_LAUNCH_NONCE", "HARBOR_CREDENTIAL_PIPE", "HARBOR_REMOTE_ONLY"):
        os.environ.pop(key, None)
    _guard_subprocesses()
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    _trust_stub_engine(args.engine_port)
    import uvicorn
    # Like every launch of the service: the caller's port proves "this is the Harbor app", so a
    # forwarded address is never trusted (tests/test_rc3_backend_launch.py).
    uvicorn.run("service.main:app", proxy_headers=False, host="127.0.0.1", port=args.port,
                log_level="warning", timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()

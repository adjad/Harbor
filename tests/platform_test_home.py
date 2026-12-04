"""The guard every connected-platform test module calls first (docs/platforms.md).

Those modules create and delete `MOE_DIR / "platforms"`. The repository's
conftest.py points HARBOR_HOME at a throwaway folder for a normal pytest run, but
a module can still be reached without it (`--noconftest`, another rootdir, a
script, a runner that copies the environment by hand), and then `MOE_DIR` falls
back to the real `~/.moe`. This refuses to go on, before anything is created or
deleted, unless Harbor's data folder is a temporary one:

- HARBOR_HOME is set and not blank (unset or empty would mean the real ~/.moe);
- it is inside the system's temporary folders;
- it is not the account's real ~/.moe, inside it, or above it (the account's home
  is read from the password database, so a test that moved $HOME can't hide it);
- service.paths resolved MOE_DIR to that same folder.

Call it at the top of the module, before importing anything from `service`:

    from tests.platform_test_home import require_isolated_harbor_home
    require_isolated_harbor_home()
"""
from __future__ import annotations

import os
import pwd
import sys
import tempfile
from pathlib import Path


class UnsafeHarborHome(RuntimeError):
    """Harbor's data folder is not a disposable test folder."""


def _temporary_roots() -> list[Path]:
    roots = {Path(tempfile.gettempdir()), Path("/tmp"), Path("/private/tmp"), Path("/private/var/folders"),
             Path("/var/folders")}
    return [root.resolve() for root in roots if root.exists()]


def _real_harbor_home() -> Path:
    return (Path(pwd.getpwuid(os.getuid()).pw_dir) / ".moe").resolve()


def check_isolated(raw: str | None) -> Path:
    """The resolved test folder for a HARBOR_HOME value, or UnsafeHarborHome."""
    if raw is None or not raw.strip():
        raise UnsafeHarborHome("HARBOR_HOME is unset or empty, so Harbor's data folder would be the real "
                               "~/.moe. Set it to a temporary folder (conftest.py does this for pytest).")
    home = Path(raw.strip()).expanduser().resolve()
    real = _real_harbor_home()
    if home == real or home.is_relative_to(real) or real.is_relative_to(home):
        raise UnsafeHarborHome(f"HARBOR_HOME {home} is, holds or sits inside the real ~/.moe.")
    if not any(home.is_relative_to(root) for root in _temporary_roots()):
        raise UnsafeHarborHome(f"HARBOR_HOME {home} is not inside a temporary folder.")
    return home


def require_isolated_harbor_home() -> Path:
    home = check_isolated(os.environ.get("HARBOR_HOME"))
    paths = sys.modules.get("service.paths")
    resolved = paths.MOE_DIR.resolve() if paths is not None else None
    if resolved is None:
        from service.paths import MOE_DIR
        resolved = MOE_DIR.resolve()
    if resolved != home:
        raise UnsafeHarborHome(f"service.paths resolved Harbor's data folder to {resolved}, not {home}.")
    return home

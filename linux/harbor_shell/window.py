"""`harbor window`: what cli.py calls to open Harbor's card."""
from __future__ import annotations

import faulthandler
import sys
from typing import Callable

from .client import EXIT_START_FAILED

NO_CAIRO = ("Harbor cannot draw its window: pycairo is missing. Install it with "
            "`sudo apt install python3-gi-cairo` (Fedora: `sudo dnf install python3-cairo`).")


def prepare(layout) -> None:
    """Before anything imports `gi`: see surface/layer.py. cli.py calls it ahead of its own checks."""
    from .surface import layer

    try:
        faulthandler.enable()       # a crash in GTK's own code then names the line it came from
    except (AttributeError, OSError, RuntimeError, ValueError):
        pass                        # started with nowhere to write
    layer.preload(layout.backend_root.parent / "layer-shell" if layout.packaged else None)


def run(layout, *, self_test: str | None = None, timeout: float = 1800, hidden: bool = False) -> int:
    """Opens the card and stays until Harbor quits, or asks one question through it (`self_test`)."""
    try:
        import cairo  # noqa: F401
    except ImportError:
        print(NO_CAIRO, file=sys.stderr, flush=True)
        return EXIT_START_FAILED
    from .cli import start_for_window

    def start(say: Callable[..., None], agreed: bool, vault: str | None = None, vault_pending: str | None = None,
              unlock: tuple | None = None):
        # The self-test is a command somebody typed, like `harbor ask`: it may download, but it never
        # answers the vault or unlocks it, which only the card's own buttons and box do.
        # An unlock may go with the answer whose start found the vault locked.
        if self_test is None and (vault is not None or unlock is not None):
            return start_for_window(layout, say, agreed, **({"vault": vault, "vault_pending": vault_pending}
                                                            if vault is not None else {}),
                                    **({"unlock": unlock} if unlock is not None else {}))
        return start_for_window(layout, say, agreed or self_test is not None)

    if self_test is not None:
        from .card import selftest

        return selftest.run(start, self_test, timeout, lambda text: print(text, flush=True))
    from .card import app

    return app.run(start, hidden=hidden)

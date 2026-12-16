"""Asking Harbor's own card to do what only a focused window can do.

`service.linux.executors.ask_shell` owns the connection to the shell. Where it is missing, or
no card is connected, `ask` answers None and the caller says the card must be open. An answer
with ok False may mean the card never replied, so a change it was asked for is unknown then."""
from __future__ import annotations


def ask(kind: str, payload: dict, timeout: float = 20.0) -> dict | None:
    """The shell's answer to `kind`, or None when no shell answered."""
    try:
        from service.linux import executors
        request = executors.ask_shell
    except (ImportError, AttributeError):
        return None
    answer = request(kind, dict(payload), timeout)
    return answer if isinstance(answer, dict) else None


def available() -> bool:
    """A card that can answer is built into this copy of Harbor."""
    try:
        from service.linux import executors
    except ImportError:
        return False
    return callable(getattr(executors, "ask_shell", None))

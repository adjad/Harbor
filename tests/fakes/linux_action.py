"""The running action a Linux handler needs when a test calls it without the outbox: what
service/linux/executors.py call() sets up, with nobody who gives up on it."""
from __future__ import annotations

import contextlib

from service.linux import executors


@contextlib.contextmanager
def action():
    this = executors.Start(checked=True)
    token = executors._current.set(this)
    try:
        yield this
    finally:
        this.end()
        executors._current.reset(token)

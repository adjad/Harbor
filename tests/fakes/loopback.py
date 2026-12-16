"""A listening socket on 127.0.0.1 for a test's stand-in server.

GitHub's Simulation QA runs each test file on a Mac in a sandbox that refuses every socket. There the
one test that asked is skipped. Anywhere else, Linux above all, a refusal is a failure."""
from __future__ import annotations

import socket
import sys

import pytest


def listen() -> socket.socket:
    try:
        return socket.create_server(("127.0.0.1", 0))
    except PermissionError:
        if sys.platform != "darwin":
            raise
        pytest.skip("needs a socket on 127.0.0.1 (refused by this sandbox)")


def needed() -> None:
    """For a test in which Harbor itself opens the socket."""
    listen().close()

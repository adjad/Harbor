"""Accounts, optional downloads and setup's progress (service/setup): the routes Settings
and first-run setup use. Each provider registers its own account kind; this file names no
tools, because a tool's state belongs to the part that runs it."""
from __future__ import annotations

AREA = "accounts"
TOOLS = {}


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    """The kinds of account the screen leaves out here, with why."""
    from service.setup import connections
    return [(f"{title} account", "limited", why) for title, why in connections.hidden()]


def routers() -> list:
    from service.setup.linux_api import router
    return [router]

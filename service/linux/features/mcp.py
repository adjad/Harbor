"""MCP servers on Linux: the same ~/.moe/mcp.json as on a Mac (service/mcp), started by the
service at start-up. The file only gets a row in `harbor doctor`, so a file that isn't used
says why. Doctor asks in a process of its own, where no server runs, so the row says only
what the file says, never whether a server is running. The MCP manager registers the
servers' tools itself, so TOOLS is empty. Doctor must only look, so this file imports
service.mcp_file alone, never service.mcp, whose imports create the data folder and open
its stores."""
from __future__ import annotations

AREA = "mcp"
TOOLS = {}
NAME = "MCP servers"


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    from service import mcp_file
    problem = mcp_file.problem(mcp_file.CONFIG_PATH)
    enabled = mcp_file.enabled(mcp_file.CONFIG_PATH)
    if problem:
        state = "limited" if enabled else "missing"
        return [(NAME, state, f"{_count(enabled)} set up. {problem}" if enabled else problem)]
    if not enabled:
        return [(NAME, "ok", f"None are set up. Harbor starts the servers listed in {mcp_file.shown(mcp_file.CONFIG_PATH)}.")]
    return [(NAME, "ok", f"{_count(enabled)} set up. Harbor starts {'it' if len(enabled) == 1 else 'them'} when it starts.")]


def _count(names: list[str]) -> str:
    return "1 server" if len(names) == 1 else f"{len(names)} servers"

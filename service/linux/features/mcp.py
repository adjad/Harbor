"""MCP servers on Linux: the same ~/.moe/mcp.json as on a Mac (service/mcp), started by the
service at start-up. The file only gets a row in `harbor doctor`, so a server that never
starts says why. Its tools are registered by the MCP manager itself, so TOOLS is empty."""
from __future__ import annotations

AREA = "mcp"
TOOLS = {}
NAME = "MCP servers"


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    from service import mcp
    problem = mcp.config_problem()
    if problem:
        return [(NAME, "missing", problem)]
    enabled = mcp.manager.enabled()
    if not enabled:
        return [(NAME, "ok", f"None are set up. Harbor starts the servers listed in {mcp._shown(mcp.CONFIG_PATH)}.")]
    started = {server.name: server for server in mcp.manager.servers.values()}
    if not started:
        return [(NAME, "limited", f"{_count(enabled)} set up, not started yet. They start with Harbor.")]
    down = [name for name in enabled if name not in started or not started[name].running]
    if not down:
        return [(NAME, "ok", f"{_count(enabled)} running.")]
    first = started.get(down[0])
    why = f": {first.error.rstrip('.')}" if first is not None and first.error else ""
    return [(NAME, "limited", f"{len(enabled) - len(down)} of {len(enabled)} running. "
                              f"“{down[0]}” isn't running{why}.")]


def _count(names: list[str]) -> str:
    return "1 server" if len(names) == 1 else f"{len(names)} servers"

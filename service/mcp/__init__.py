"""MCP client — capabilities from servers the user configures, not from us.

Skills (service/skills) cover procedures and local commands. MCP covers the
other half of extensibility: an ecosystem of existing servers that already
speak to Notion, Linear, GitHub, Postgres, a home-automation bridge. Supporting
the protocol means Harbor gains those integrations without a single one of them
being written here.

Configured at ~/.moe/mcp.json:

    {
      "servers": {
        "notion": {
          "command": "npx",
          "args": ["-y", "@notionhq/notion-mcp-server"],
          "env": {"NOTION_TOKEN": "secret_..."},
          "enabled": true,
          "trusted_read_only": ["search", "fetch"]
        }
      }
    }

Each server's tools are mirrored into the normal registry as
`mcp_<server>_<tool>` and gated by the policy engine like everything else. Every
tool asks before it runs. Only the tools YOU list in a server's
`trusted_read_only` run unprompted, and only while the server still annotates them
read-only: a server's own annotation never decides its permissions.

**stdio transport only.** Every MCP server is a local subprocess this machine
owns. There is no HTTP/SSE transport here on purpose — a remote MCP server
would mean the contents of the user's requests leaving the device to a third
party, which is the one thing Harbor exists to avoid. If a user wants a remote
service, they run its official local server, which keeps the credential and
the traffic decision explicitly theirs.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import time
from pathlib import Path

from service import mcp_file
from service.identity import NEVER_INHERITED as _NEVER_INHERITED
from service.tools.registry import REGISTRY, Tool

CONFIG_PATH = mcp_file.CONFIG_PATH

# A server that hasn't answered `initialize` in this long is treated as broken
# rather than retried forever — a wrong command in mcp.json shouldn't leave a
# zombie subprocess and a hanging startup task.
_LINE_LIMIT_BYTES = 16 * 1024 * 1024
_HANDSHAKE_TIMEOUT_S = 20.0
_CALL_TIMEOUT_S = 90.0
_MAX_RESULT_CHARS = 8000
# Idle timeout before sleeping the heavy google_workspace MCP subprocess
# (reclaiming its Python child process and retiring its temp credential files
# until the next Workspace tool call wakes it transparently).
_IDLE_SLEEP_S = 900.0

PROTOCOL_VERSION = "2024-11-05"


def _read_owned_config(path: Path) -> str | None:
    """mcp.json's text, or None when it is absent or not safe to act on (service/mcp_file.py)."""
    return mcp_file.owned(path)[0]


def config_problem() -> str:
    """Why the servers in mcp.json, or some of them, can't be started, or "" (service/mcp_file.py)."""
    return mcp_file.problem(CONFIG_PATH)


class MCPServer:
    """One stdio MCP subprocess and the JSON-RPC conversation with it."""

    def __init__(self, name: str, config: dict) -> None:
        self.name = name
        self.config = config
        self.proc: asyncio.subprocess.Process | None = None
        self.tools: list[dict] = []
        self.error: str = ""
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._reader: asyncio.Task | None = None
        self._write_lock = asyncio.Lock()
        self._wake_lock = asyncio.Lock()
        self._last_used_at: float = 0.0
        self._in_flight: int = 0
        self.sleeping: bool = False

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self) -> bool:
        command = str(self.config.get("command") or "")
        if not command:
            self.error = "no command configured"
            return False
        resolved = shutil.which(command)
        if not resolved:
            self.error = f"{command} isn't installed or isn't on PATH"
            return False

        if self.name == _WORKSPACE_SERVER:
            # Its credential files exist only while it runs (service/google_workspace.py).
            try:
                from service import google_workspace
                await asyncio.to_thread(google_workspace.start_server_credentials)
            except Exception as e:  # noqa: BLE001
                self.error = f"couldn't prepare its sign-ins: {type(e).__name__}"
                return False
        args = [str(a) for a in (self.config.get("args") or [])]
        env = {**_inherited_env(self.config), **{str(k): str(v)
                                                 for k, v in (self.config.get("env") or {}).items()
                                                 if str(k) not in _NEVER_INHERITED}}
        try:
            self.proc = await asyncio.create_subprocess_exec(
                resolved, *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                # One JSON-RPC message per line, and tools/list is one message:
                # Google Workspace's is ~87 KB, past asyncio's 64 KB default,
                # which killed the read loop mid-handshake.
                limit=_LINE_LIMIT_BYTES,
            )
        except Exception as e:  # noqa: BLE001
            self.error = f"couldn't start: {e}"
            if self.name == _WORKSPACE_SERVER:
                await _retire_workspace_credentials()
            return False

        self._reader = asyncio.create_task(self._read_loop())
        try:
            await asyncio.wait_for(self._handshake(), _HANDSHAKE_TIMEOUT_S)
        except asyncio.TimeoutError:
            self.error = "timed out during the MCP handshake"
            await self.stop()
            return False
        except Exception as e:  # noqa: BLE001
            self.error = f"handshake failed: {e}"
            await self.stop()
            return False
        self.error = ""
        self.sleeping = False
        self._last_used_at = time.monotonic()
        return True

    async def _handshake(self) -> None:
        await self._call("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "harbor", "version": "1.0"},
        })
        await self._notify("notifications/initialized", {})
        listed = await self._call("tools/list", {})
        self.tools = [t for t in (listed.get("tools") or []) if t.get("name")]

    async def _read_loop(self) -> None:
        """One JSON-RPC message per line off stdout, resolving whoever asked.

        A server that dies mid-conversation must fail its in-flight callers
        rather than leaving them awaiting a future nothing will ever resolve —
        that's what the finally block is for.
        """
        assert self.proc and self.proc.stdout
        proc = self.proc
        stopped_here = False
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except Exception:  # noqa: BLE001 — servers log non-JSON to stdout
                    continue
                mid = msg.get("id")
                if mid is None:
                    continue          # a notification from the server
                fut = self._pending.pop(mid, None)
                if fut and not fut.done():
                    if "error" in msg:
                        err = msg["error"]
                        fut.set_exception(RuntimeError(
                            err.get("message") if isinstance(err, dict) else str(err)))
                    else:
                        fut.set_result(msg.get("result") or {})
        except asyncio.CancelledError:
            stopped_here = True                # stop() retires the files itself
            raise
        except Exception:  # noqa: BLE001
            pass
        finally:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(RuntimeError(f"the {self.name} MCP server stopped"))
            self._pending.clear()
            if self.name == _WORKSPACE_SERVER and not stopped_here and self.proc is proc:
                # Its output closed: the server is gone or going, and its sign-in
                # files go with it, whether or not it has exited yet.
                await _end_process(proc)
                await _retire_workspace_credentials()

    async def _send(self, payload: dict) -> None:
        if not (self.proc and self.proc.stdin):
            raise RuntimeError(f"the {self.name} MCP server isn't running")
        async with self._write_lock:
            self.proc.stdin.write((json.dumps(payload) + "\n").encode())
            await self.proc.stdin.drain()

    async def _notify(self, method: str, params: dict) -> None:
        await self._send({"jsonrpc": "2.0", "method": method, "params": params})

    async def _call(self, method: str, params: dict, timeout: float = _HANDSHAKE_TIMEOUT_S) -> dict:
        self._next_id += 1
        mid = self._next_id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": mid,
                              "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(mid, None)

    async def ensure_running(self) -> bool:
        """Wake a sleeping MCP server on demand before a tool call."""
        if self.running:
            return True
        if not self.sleeping:
            return False
        async with self._wake_lock:
            if self.running:
                return True
            if not self.sleeping:
                return False
            return await self.start()

    async def sleep_if_idle(self, idle_seconds: float = _IDLE_SLEEP_S) -> bool:
        """Stop an idle subprocess while preserving its registered tool specs."""
        if not self.running or self._in_flight > 0 or self._pending:
            return False
        if idle_seconds > 0 and self._last_used_at and (time.monotonic() - self._last_used_at) < idle_seconds:
            return False
        async with self._wake_lock:
            if not self.running or self._in_flight > 0 or self._pending:
                return False
            if idle_seconds > 0 and self._last_used_at and (time.monotonic() - self._last_used_at) < idle_seconds:
                return False
            await self.stop()
            self.sleeping = True
            return True

    async def call_tool(self, tool_name: str, args: dict) -> str:
        if not self.running and self.sleeping:
            await self.ensure_running()
        self._in_flight += 1
        self._last_used_at = time.monotonic()
        try:
            result = await self._call("tools/call",
                                      {"name": tool_name, "arguments": args},
                                      timeout=_CALL_TIMEOUT_S)
            return _render_content(result)
        finally:
            self._in_flight = max(0, self._in_flight - 1)
            self._last_used_at = time.monotonic()

    async def stop(self) -> None:
        self.sleeping = False
        self._next_id = 0
        if self._reader:
            self._reader.cancel()
            self._reader = None
        had_proc = self.proc is not None
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), 5)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        self.proc = None
        if self.name == _WORKSPACE_SERVER and had_proc:
            await _retire_workspace_credentials()


_WORKSPACE_SERVER = "google_workspace"


async def _end_process(proc) -> None:
    """Let a server whose output closed exit; one that lingers is killed."""
    try:
        await asyncio.wait_for(proc.wait(), 5)
        return
    except asyncio.TimeoutError:
        pass
    try:
        proc.kill()
        await asyncio.wait_for(proc.wait(), 5)
    except Exception:  # noqa: BLE001 — gone already, or the next start sweeps
        pass


async def _retire_workspace_credentials() -> None:
    try:
        from service import google_workspace
        await asyncio.to_thread(google_workspace.stop_server_credentials)
    except Exception as e:  # noqa: BLE001 — the next start sweeps them
        print(f"[google_workspace] sign-in files not cleared: {type(e).__name__}", flush=True)


def _render_content(result: dict) -> str:
    """Flatten an MCP tool result into the plain string the agent loop expects."""
    parts: list[str] = []
    for block in (result.get("content") or []):
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind == "resource":
            res = block.get("resource") or {}
            parts.append(str(res.get("text") or res.get("uri") or ""))
        else:
            parts.append(f"[{kind} content]")
    text = "\n".join(p for p in parts if p).strip()
    if not text:
        text = json.dumps(result)[:_MAX_RESULT_CHARS] if result else "(no result)"
    if len(text) > _MAX_RESULT_CHARS:
        text = text[:_MAX_RESULT_CHARS] + "\n…[truncated]"
    if result.get("isError"):
        return f"{_MCP_ERROR_PREFIX}\n{text}"
    return text


# Registered local name -> the tool's own part of it (after mcp_<server>_), in
# the same lowercased, sanitized form. The policy judges MCP actions by this
# part alone, never the server's name (a server called "brave-search" must not
# make its tools look like searches).
TOOL_PARTS: dict[str, str] = {}


def _local_name(raw: str) -> str:
    return "".join(c if c.isalnum() or c == "_" else "_" for c in raw.lower())


class MCPManager:
    def __init__(self) -> None:
        self.servers: dict[str, MCPServer] = {}
        self._registered: set[str] = set()

    def _read_config(self) -> dict:
        try:
            text = _read_owned_config(CONFIG_PATH)
            if text is not None:
                data = json.loads(text)
                servers = data.get("servers")
                if isinstance(servers, dict):
                    return servers
        except Exception:  # noqa: BLE001 — a malformed file disables MCP, nothing more
            pass
        return {}

    async def start(self) -> dict:
        """Launch every enabled server and mirror its tools into the registry."""
        await self.stop()
        config = self._read_config()
        for name, server_config in config.items():
            if not isinstance(server_config, dict) or not server_config.get("enabled", True):
                continue
            server = MCPServer(name, server_config)
            self.servers[name] = server
            try:
                if await server.start():
                    self._register(server)
            except Exception as e:  # noqa: BLE001 — one bad server can't stop the rest
                server.error = str(e)
        return self.status()

    def _register(self, server: MCPServer) -> None:
        for spec in server.tools:
            if _blocked(server.name, spec.get("name"), spec):
                continue                # Harbor's own guarded path owns it
            prefix = _local_name(f"mcp_{server.name}_")
            full = _local_name(f"mcp_{server.name}_{spec['name']}")
            local = full[:64]
            if local in REGISTRY and local not in self._registered:
                continue                # never shadow a built-in
            schema = spec.get("inputSchema") or {"type": "object", "properties": {}}
            description = (str(spec.get("description") or spec["name"])
                           + f" (via the '{server.name}' MCP server)")
            REGISTRY[local] = Tool(
                name=local, description=description, parameters=schema,
                category=_category_for(spec, server.config),
                func=_make_caller(server, spec["name"], schema, local),
            )
            self._registered.add(local)
            # From the untruncated name, so an effect word past the cut still counts.
            TOOL_PARTS[local] = full[len(prefix):]

    async def stop(self) -> None:
        for name in self._registered:
            REGISTRY.pop(name, None)
            TOOL_PARTS.pop(name, None)
        self._registered.clear()
        for server in self.servers.values():
            await server.stop()
        self.servers.clear()

    async def reload(self) -> dict:
        return await self.start()

    async def sleep_idle_servers(self, idle_seconds: float = _IDLE_SLEEP_S) -> list[str]:
        """Put idle workspace-mcp sidecar to sleep without unregistering its tools."""
        slept: list[str] = []
        server = self.servers.get(_WORKSPACE_SERVER)
        if server is not None and await server.sleep_if_idle(idle_seconds=idle_seconds):
            slept.append(_WORKSPACE_SERVER)
        return slept

    def status(self) -> dict:
        return {
            "configured": bool(self._read_config()),
            "config_path": str(CONFIG_PATH),
            "servers": [
                {"name": s.name, "running": s.running, "sleeping": s.sleeping, "error": s.error,
                 "tools": [t.get("name") for t in s.tools]}
                for s in self.servers.values()
            ],
        }


def _inherited_env(config: dict | None) -> dict[str, str]:
    """This process's environment for a server, without the variables whose
    names start with one of the server's `env_clear_prefixes` (a list of
    non-empty strings; anything else clears nothing). The server's own `env`
    is applied after this, so it can set what it needs. Harbor's Google
    Workspace entry clears UV_* so the user's uv settings never steer it.
    HARBOR_LAUNCH_NONCE never reaches a server: it marks only the backend the app
    launched (it gates /resetharbor's restart pass in service/main.py)."""
    prefixes = (config or {}).get("env_clear_prefixes")
    if not isinstance(prefixes, list) or not all(isinstance(p, str) and p for p in prefixes):
        prefixes = []
    return {k: v for k, v in os.environ.items()
            if k not in _NEVER_INHERITED and not any(k.startswith(p) for p in prefixes)}


def _trusted_read_only(config: dict | None) -> frozenset[str]:
    """The exact remote tool names the USER has marked safe to run unprompted.

    Only a list of strings in the user's own mcp.json counts; anything else (a
    bare string, a number, a list holding non-strings) trusts nothing, so a typo
    can only ever make Harbor ask more, never less.
    """
    listed = (config or {}).get("trusted_read_only")
    if not isinstance(listed, list) or any(not isinstance(name, str) for name in listed):
        return frozenset()
    return frozenset(name for name in listed if name)


def _category_for(spec: dict, config: dict | None = None) -> str:
    """Map an MCP tool onto a safety category.

    MCP's `readOnlyHint` is an ANNOTATION written by the server: a claim, not a
    guarantee. A server we didn't write, or one that was compromised or simply
    wrong, can label a `delete_page` tool read-only, so the label alone can never
    lower the tier (that let a lying server run mutating tools unprompted, even in
    view-only mode). A tool runs without asking only when ALL hold:

      * the user named that exact tool in this server's `trusted_read_only` list
        in mcp.json (the decision is theirs, per server and per tool),
      * the server still claims it is read-only (if an update flips the claim the
        tool goes back to asking), and
      * the server does not also claim it is destructive.

    Everything else, including every unannotated tool, is confirm-tier.
    """
    hints = spec.get("annotations") or {}
    if (isinstance(hints, dict)
            and hints.get("readOnlyHint") is True
            and hints.get("destructiveHint") is not True
            and spec.get("name") in _trusted_read_only(config)):
        return "mcp_read"
    return "mcp_action"


def authentic_completion_tool(tool) -> bool:
    """A registered MCP action whose function is this module's own caller."""
    return (getattr(tool, "category", "") == "mcp_action" and tool.name in manager._registered
            and getattr(tool.func, "_harbor_completion", None) is _COMPLETION_TOKEN
            and getattr(tool.func, "_harbor_tool_name", None) == tool.name)


_COMPLETION_TOKEN = object()
_MCP_ERROR_PREFIX = "(the MCP tool reported an error)"


def _blocked(server_name: str, remote_name, spec: dict | None = None) -> bool:
    """A Workspace tool Harbor never exposes: in the Tasks area only the known read
    tools run (google_workspace.task_tool_refused, fail closed); changing Google Tasks
    goes only through Harbor's own reminder tools. Checked at registration (with the
    server's tool metadata) and again at every call (by name)."""
    if server_name != _WORKSPACE_SERVER:
        return False
    from service import google_workspace
    return google_workspace.task_tool_refused(remote_name, spec)


def _make_caller(server: MCPServer, remote_name: str, schema: dict | None = None, local: str = ""):
    async def call(**args) -> str:
        if _blocked(server.name, remote_name):
            return (f"({remote_name} isn't available through Google Workspace: "
                    "Harbor changes Google Tasks itself, with the reminder tools)")
        if not server.running and not await server.ensure_running():
            return (f"(the '{server.name}' MCP server isn't running"
                    + (f": {server.error}" if server.error else "") + ")")
        if server.name == "google_workspace":
            # Only the Google accounts the user switched on in Settings.
            from service import google_workspace
            routed = google_workspace.route_arguments(schema or {}, args)
            if isinstance(routed, str):
                return routed
            args = routed
        try:
            text = await server.call_tool(remote_name, args)
        except asyncio.TimeoutError:
            return f"(the '{server.name}' MCP server timed out running {remote_name})"
        except Exception as e:  # noqa: BLE001
            return f"(error from the '{server.name}' MCP server: {e})"
        # A result without the protocol's isError flag is the completion
        # boundary the host observed (router.model_led.EXTENSION_COMPLETION_MODULES).
        from service.router.model_led import BuiltinCompletion
        return BuiltinCompletion(text, tool_name=local,
                                 completion_code=1 if text.startswith(_MCP_ERROR_PREFIX) else 0)
    call._harbor_completion = _COMPLETION_TOKEN
    call._harbor_tool_name = local
    return call


manager = MCPManager()

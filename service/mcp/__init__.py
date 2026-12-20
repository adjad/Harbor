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
from service.paths import MOE_DIR
from service.tools.registry import REGISTRY, Tool

CONFIG_PATH = mcp_file.CONFIG_PATH
# Cached tool schemas for lazy-started MCP servers live outside
# ~/.moe/google_workspace so reading/writing the cache never triggers
# service/inference/use_log.py's Google Limited Use presence check.
TOOL_CACHE_DIR = MOE_DIR / "mcp-cache"
MCP_IDLE_TIMEOUT_S = 600.0
_LAZY_SERVERS = frozenset({"google_workspace"})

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
        self._start_lock = asyncio.Lock()
        self._wake_lock = self._start_lock
        self.last_used_at: float | None = None
        self._last_used_at: float = 0.0
        self._in_flight: int = 0
        self.sleeping: bool = False

    def touch(self, now: float | None = None) -> None:
        stamp = time.monotonic() if now is None else now
        self.last_used_at = stamp
        self._last_used_at = stamp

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
        self.touch()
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
        self.touch()
        try:
            result = await self._call("tools/call",
                                      {"name": tool_name, "arguments": args},
                                      timeout=_CALL_TIMEOUT_S)
            return _render_content(result)
        finally:
            self._in_flight = max(0, self._in_flight - 1)
            self.touch()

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
    def __init__(self, *, idle_timeout_s: float | None = None) -> None:
        self.servers: dict[str, MCPServer] = {}
        self._registered: set[str] = set()
        self._idle_timeout_override = idle_timeout_s
        self._idle_task: asyncio.Task | None = None

    @property
    def idle_timeout_s(self) -> float:
        if self._idle_timeout_override is not None:
            return self._idle_timeout_override
        raw = os.environ.get("HARBOR_MCP_IDLE_TIMEOUT_S", "").strip()
        if raw:
            try:
                value = float(raw)
                if value > 0:
                    return value
            except ValueError:
                pass
        return MCP_IDLE_TIMEOUT_S

    def _should_lazy_start(self, name: str, server_config: dict | None) -> bool:
        cfg = server_config if isinstance(server_config, dict) else {}
        if "lazy" in cfg:
            return bool(cfg.get("lazy"))
        return name in _LAZY_SERVERS

    def _workspace_linked(self) -> bool:
        try:
            from service import google_workspace
            return bool(google_workspace.enabled_accounts())
        except Exception:  # noqa: BLE001
            return False

    def _cache_path(self, name: str) -> Path:
        return TOOL_CACHE_DIR / f"{_local_name(name)}.json"

    def _load_tool_cache(self, name: str) -> list[dict]:
        path = self._cache_path(name)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return []
        try:
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [t for t in data if isinstance(t, dict) and t.get("name")]

    def _save_tool_cache(self, server: MCPServer) -> None:
        if not server.tools:
            return
        try:
            TOOL_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            os.chmod(TOOL_CACHE_DIR, 0o700)
            path = self._cache_path(server.name)
            tmp = path.with_suffix(".tmp")
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(server.tools, handle)
                tmp.replace(path)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        except OSError:
            pass

    def _ensure_idle_reaper(self) -> None:
        if self._idle_task is not None and not self._idle_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if not any(s.running and self._should_lazy_start(s.name, s.config) for s in self.servers.values()):
            return
        self._idle_task = loop.create_task(self._idle_reaper_loop())

    async def _idle_reaper_loop(self) -> None:
        try:
            while True:
                if not any(s.running and self._should_lazy_start(s.name, s.config) for s in self.servers.values()):
                    return
                interval = min(60.0, max(0.05, self.idle_timeout_s / 2.0))
                await asyncio.sleep(interval)
                await self.reap_idle()
        except asyncio.CancelledError:
            raise
        finally:
            self._idle_task = None

    async def reap_idle(self, *, now: float | None = None) -> list[str]:
        """Stop lazy-started MCP servers that have been idle past idle_timeout_s.

        Keeps their discovered tool entries registered in REGISTRY so the next
        tool call transparently starts the subprocess back up on demand.
        """
        current = time.monotonic() if now is None else now
        timeout = self.idle_timeout_s
        stopped: list[str] = []
        for server in list(self.servers.values()):
            if not server.running or not self._should_lazy_start(server.name, server.config):
                continue
            if server._in_flight > 0 or server._pending:
                continue
            if server.last_used_at is not None and (current - server.last_used_at) >= timeout:
                async with server._start_lock:
                    if (server.running and server._in_flight == 0 and not server._pending
                            and server.last_used_at is not None
                            and (current - server.last_used_at) >= timeout):
                        await server.stop()
                        server.sleeping = True
                        stopped.append(server.name)
        return stopped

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

    async def start(self, *, eager_servers: set[str] | frozenset[str] = frozenset()) -> dict:
        """Prepare enabled servers; lazy servers (e.g. google_workspace) stay
        dormant at boot and start on demand when a tool or sign-in is invoked."""
        await self.stop()
        config = self._read_config()
        for name, server_config in config.items():
            if not isinstance(server_config, dict) or not server_config.get("enabled", True):
                continue
            server = MCPServer(name, server_config)
            self.servers[name] = server
            if self._should_lazy_start(name, server_config) and name not in eager_servers:
                # Never spawn workspace-mcp eagerly at boot. If Workspace is
                # linked and a cached tool catalog exists, mirror the cached
                # schemas into REGISTRY so the first tool call wakes the server
                # transparently; if unlinked, keep zero subprocesses and tools.
                if name == _WORKSPACE_SERVER and not self._workspace_linked():
                    continue
                cached = self._load_tool_cache(name)
                if cached:
                    server.tools = cached
                    self._register(server)
                continue
            try:
                if await server.start():
                    self._save_tool_cache(server)
                    self._register(server)
            except Exception as e:  # noqa: BLE001 — one bad server can't stop the rest
                server.error = str(e)
        self._ensure_idle_reaper()
        return self.status()

    async def ensure_started(self, name: str) -> MCPServer | None:
        """Start a configured MCP server on demand (serialized per server)."""
        server = self.servers.get(name)
        if server is None:
            config = self._read_config()
            server_config = config.get(name)
            if not isinstance(server_config, dict) or not server_config.get("enabled", True):
                return None
            server = MCPServer(name, server_config)
            self.servers[name] = server
        async with server._start_lock:
            if server.running:
                server.touch()
                return server
            try:
                ok = await server.start()
            except Exception as e:  # noqa: BLE001
                server.error = str(e)
                return None
            if not ok:
                return None
            self._save_tool_cache(server)
            self._register(server)
            self._ensure_idle_reaper()
            return server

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
                func=_make_caller(server, spec["name"], schema, local, mgr=self),
            )
            self._registered.add(local)
            # From the untruncated name, so an effect word past the cut still counts.
            TOOL_PARTS[local] = full[len(prefix):]

    async def stop(self) -> None:
        if self._idle_task is not None and not self._idle_task.done():
            self._idle_task.cancel()
            try:
                await self._idle_task
            except asyncio.CancelledError:
                pass
        self._idle_task = None
        for name in self._registered:
            REGISTRY.pop(name, None)
            TOOL_PARTS.pop(name, None)
        self._registered.clear()
        for server in self.servers.values():
            await server.stop()
        self.servers.clear()

    async def reload(self, *, eager_servers: set[str] | frozenset[str] = frozenset()) -> dict:
        return await self.start(eager_servers=eager_servers)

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
                 "lazy": self._should_lazy_start(s.name, s.config),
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


def _make_caller(server: MCPServer, remote_name: str, schema: dict | None = None,
                 local: str = "", *, mgr: MCPManager | None = None):
    async def call(**args) -> str:
        if _blocked(server.name, remote_name):
            return (f"({remote_name} isn't available through Google Workspace: "
                    "Harbor changes Google Tasks itself, with the reminder tools)")
        if server.name == "google_workspace":
            # Only the Google accounts the user switched on in Settings.
            # Check before waking a dormant server so unlinked calls never spawn it.
            from service import google_workspace
            routed = google_workspace.route_arguments(schema or {}, args)
            if isinstance(routed, str):
                return routed
            args = routed
        owner = mgr if mgr is not None else manager
        active_server = server
        if not active_server.running:
            if owner._should_lazy_start(active_server.name, active_server.config):
                started = await owner.ensure_started(active_server.name)
                if started is not None:
                    active_server = started
            elif active_server.sleeping:
                await active_server.ensure_running()
        if not active_server.running:
            return (f"(the '{active_server.name}' MCP server isn't running"
                    + (f": {active_server.error}" if active_server.error else "") + ")")
        try:
            text = await active_server.call_tool(remote_name, args)
        except asyncio.TimeoutError:
            return f"(the '{active_server.name}' MCP server timed out running {remote_name})"
        except Exception as e:  # noqa: BLE001
            return f"(error from the '{active_server.name}' MCP server: {e})"
        # A result without the protocol's isError flag is the completion
        # boundary the host observed (router.model_led.EXTENSION_COMPLETION_MODULES).
        from service.router.model_led import BuiltinCompletion
        return BuiltinCompletion(text, tool_name=local,
                                 completion_code=1 if text.startswith(_MCP_ERROR_PREFIX) else 0)
    call._harbor_completion = _COMPLETION_TOKEN
    call._harbor_tool_name = local
    return call


manager = MCPManager()

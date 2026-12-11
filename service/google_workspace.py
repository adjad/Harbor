"""Settings-driven setup of the local Google Workspace MCP server.

Gmail, Calendar and Drive reach Harbor through the existing MCP client
(service/mcp): this module only writes the `google_workspace` entry into
~/.moe/mcp.json, warms the first-run download, restarts the MCP manager, and
fetches the Google sign-in link from the server's own auth tool. The server is
`workspace-mcp`, pinned to one version (PACKAGE), run by uvx as a local stdio
subprocess, so mail and files go Google -> this Mac and nothing is relayed
through a third party. The app bundles its own uvx (find_uvx prefers it) and
runs it with Harbor-owned uv dirs (uv_env), never the user's own uv state; the
first enable downloads workspace-mcp from PyPI.

The OAuth client is the one Google sign-in used (gmail_source.resolve_client:
the user's own Desktop client, else the build's built-in one); the first
connect sets the server up with it (gmail_source._ensure_workspace). It lives
in mcp.json, written 0600 like the rest of ~/.moe's personal files.
Tools keep the MCP client's normal rule: confirm-tier unless the user lists them
in `trusted_read_only`; only plainly read-only lookups are pre-listed here.

On Linux nothing secret is kept in this module's files. workspace-mcp reads each account's
refresh token and client secret from a JSON file and has no other way to be given them, so
those files exist only while it runs, 0600 in a 0700 folder on the session's memory file
system ($XDG_RUNTIME_DIR), and go when it stops and before it starts. mcp.json names the
client id alone: the secret is in the password store, and the server needs it only to sign
people in by itself, which Harbor's own consent replaces there. For the same reason only
the read-only lookups are offered there: a write would need a grant the server can't get.
Without such a folder the server is not offered at all (unavailable).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import threading
from pathlib import Path

from service.mcp import CONFIG_PATH, manager
from service.paths import MOE_DIR

SERVER = "google_workspace"
# Pinned, never "latest": the server is handed the user's OAuth client and the
# refresh tokens of every account switched on, so a new release is taken
# deliberately. 2.2.0 is the newest release uv had resolved locally during
# 0.5.0 dev1 testing; it has --tool-tier, start_google_auth and
# WORKSPACE_MCP_CREDENTIALS_DIR, which this module relies on.
PACKAGE = "workspace-mcp==2.2.0"
# workspace-mcp's own dependencies float, so uvx resolves them as of a fixed
# date (every first connect installs the server). DEPENDENCY_CUTOFF is at least
# two weeks older than the pin was set; PACKAGE itself was published after it
# (2026-10-23), so it alone gets a later cutoff. The Python is fixed as well:
# the tree was resolved for 3.12 (workspace-mcp needs >=3.10).
DEPENDENCY_CUTOFF = "2026-10-12T00:00:00Z"
PACKAGE_CUTOFF = "workspace-mcp=2026-10-24T00:00:00Z"
SERVER_PYTHON = "3.12"
_SERVER_ARGS = ("--exclude-newer", DEPENDENCY_CUTOFF, "--exclude-newer-package", PACKAGE_CUTOFF,
                "--python", SERVER_PYTHON, "--from", PACKAGE, "workspace-mcp")
# uvx options Harbor writes before the server name; _pinned_args replaces them.
_UVX_OPTIONS = ("--exclude-newer", "--exclude-newer-package", "--python", "--from")
# Which client the server entry was set up with (mcp.json key next to "env"):
# "builtin" (the client this build ships) or "user". A built-in id is never
# taken for the user's own, even after a new build ships a different one.
CLIENT_SOURCE_KEY = "harbor_client_source"
TIERS = ("core", "extended", "complete")
# Read-only lookups safe to run unprompted. Honoured only while the server still
# annotates them read-only (see service.mcp._category_for), so a wrong name here
# just means Harbor asks.
TRUSTED_READ_ONLY = [
    "search_gmail_messages", "get_gmail_message_content", "get_gmail_messages_content_batch",
    "get_gmail_thread_content", "list_gmail_labels", "list_calendars", "get_events",
    "search_drive_files", "list_drive_items", "get_drive_file_content",
    "get_doc_content", "read_sheet_values", "get_presentation", "get_form",
    "get_messages", "search_messages", "list_spaces",
    "list_tasks", "get_task", "list_task_lists",
    "list_contacts", "get_contact", "search_contacts",
]
# The server's per-account sign-ins. Harbor owns this folder: every connected
# account (each sign-in switches Workspace on) gets a credential file here,
# written from Harbor's own Google sign-in.
CREDENTIALS_DIR = MOE_DIR / "google_workspace" / "credentials"
TOKEN_URI = "https://oauth2.googleapis.com/token"
# Linux: mcp.json's mark that this entry's client secret is in the password store.
SECRET_STORE_KEY = "harbor_client_secret_store"
_SECRET_ENV = "GOOGLE_OAUTH_CLIENT_SECRET"


def _linux() -> bool:
    from service import hostplatform
    return hostplatform.IS_LINUX


def _in_memory(path: Path) -> bool:
    """Whether `path` is on a file system that lives in memory, by /proc's mount list."""
    try:
        real = os.path.realpath(path)
        best, kind = "", ""
        for line in Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="replace").splitlines():
            left, _, right = line.partition(" - ")
            mount = left.split(" ")[4].replace("\\040", " ")
            # The last one listed for a path is the one on top.
            if (real == mount or real.startswith(mount.rstrip("/") + "/")) and len(mount) >= len(best):
                best, kind = mount, right.split(" ")[0]
        return kind in ("tmpfs", "ramfs")
    except (OSError, IndexError):
        return False


def _session_dir() -> Path | None:
    """$XDG_RUNTIME_DIR when it is this user's alone and in memory, else None."""
    import stat
    raw = os.environ.get("XDG_RUNTIME_DIR", "")
    if not os.path.isabs(raw):
        return None
    try:
        info = os.lstat(raw)
    except OSError:
        return None
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None
    return Path(raw) if _in_memory(Path(raw)) else None


def unavailable() -> str:
    """Linux: why the Google tools can't run in this session, or ""."""
    if not _linux() or _session_dir() is not None:
        return ""
    return ("Google tools are off because this session has no private folder in memory for their sign-in. "
            "Mail, calendar and tasks still work.")


def _server_dir() -> Path:
    """Linux: the folder for one Harbor home's running server. Its name keeps
    "google_workspace" so the rules that stop tools reading that folder cover it."""
    base = _session_dir()
    if base is None:
        raise OSError("no private folder in memory")
    home = hashlib.sha256(str(MOE_DIR).encode("utf-8")).hexdigest()[:12]
    return base / "harbor" / "google_workspace" / home


def _creds() -> Path:
    """Where the running server's credential files are."""
    if _linux():
        try:
            return _server_dir() / "credentials"
        except OSError:
            pass                    # nothing is ever written there (_private_dir refuses)
    return CREDENTIALS_DIR
# Read-only Workspace scopes, requested at every sign-in together with mail,
# calendar and the read-write Google Tasks scope (gmail_source._consent_scopes,
# HARBOR_ONLY_SCOPES). Writes (sending, editing files) stay with the server's own
# sign-in, which can ask for write scopes on demand.
WORKSPACE_SCOPES = (
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/documents.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/presentations.readonly",
    "https://www.googleapis.com/auth/chat.messages.readonly",
    "https://www.googleapis.com/auth/chat.spaces.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
    "https://www.googleapis.com/auth/contacts.readonly",
)
FULL_SCOPE = WORKSPACE_SCOPES[0]
# Changing Google Tasks is Harbor's own (service/google_tasks_source.py: the
# reminder confirm rules and a re-read before every change). Its scope is never
# written into the server's credential files, so the server's Google client asks
# only for the scopes listed there when it refreshes; and the server's tools in the
# Tasks area are refused unless they are on TASK_READ_TOOLS (task_tool_refused), so a
# renamed or new task-writing tool in a later server version is refused too.
# BLOCKED_TOOLS is a second layer naming the known writers. The refresh token itself
# still carries the grant, so the tool barrier is what stops the server: it can only
# act through tools Harbor calls. The read tools keep working on tasks.readonly.
HARBOR_ONLY_SCOPES = ("https://www.googleapis.com/auth/tasks",)
TASK_READ_TOOLS = frozenset({"list_tasks", "get_task", "list_task_lists", "get_task_list"})
BLOCKED_TOOLS = frozenset({
    "manage_task", "manage_task_list", "create_task", "update_task", "delete_task",
    "move_task", "clear_completed_tasks", "create_task_list", "update_task_list",
    "delete_task_list",
})
_TASKS_AREA = re.compile(r"task", re.I)


def _tags(value) -> set[str]:
    """Every string under a "tags" key anywhere in a tool's _meta (FastMCP puts its
    tags there); empty when the server sends none."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "tags" and isinstance(item, list):
                found |= {str(tag).casefold() for tag in item if isinstance(tag, str)}
            else:
                found |= _tags(item)
    elif isinstance(value, list):
        for item in value:
            found |= _tags(item)
    return found


def in_tasks_area(name, spec: dict | None = None) -> bool:
    """A Workspace tool about Google Tasks: its name says "task", or its annotation
    title or _meta tags do. Wide on purpose: a false match only hides a tool."""
    if _TASKS_AREA.search(str(name or "")):
        return True
    spec = spec if isinstance(spec, dict) else {}
    hints = spec.get("annotations") if isinstance(spec.get("annotations"), dict) else {}
    if _TASKS_AREA.search(str(hints.get("title") or "")):
        return True
    return any(_TASKS_AREA.search(tag) for tag in _tags(spec.get("_meta")))


def task_tool_refused(name, spec: dict | None = None) -> bool:
    """Fail closed: a Tasks-area tool runs only when it is a known read tool; the
    known writers are refused by name as well."""
    name = str(name or "")
    if name in BLOCKED_TOOLS:
        return True
    if _linux() and name not in TRUSTED_READ_ONLY:
        return True                 # its sign-in there can only read (module docstring)
    return in_tasks_area(name, spec) and name not in TASK_READ_TOOLS
_UVX_FALLBACKS = ("~/.local/bin/uvx", "/opt/homebrew/bin/uvx", "/usr/local/bin/uvx")
# The uvx the app bundle ships (build-support/uv_tool.py writes
# Contents/Resources/bin/uv and uvx, signed with the app). The backend runs
# from Contents/Resources/backend, so it is two levels above this package.
_BACKEND = Path(__file__).resolve().parents[1]
BUNDLED_UVX = (_BACKEND.parent / "bin" / "uvx"
               if _BACKEND.name == "backend" and _BACKEND.parent.name == "Resources" else None)
# Harbor's own uv state, so running workspace-mcp never touches the user's uv
# cache, tools or managed Pythons (uvx may fetch a Python for the server).
UV_HOME = MOE_DIR / "uv"


def uv_env() -> dict[str, str]:
    """The only UV_* settings uvx sees: Harbor's dirs, and no uv.toml or
    pyproject config from the user (UV_NO_CONFIG)."""
    return {"UV_CACHE_DIR": str(UV_HOME / "cache"), "UV_TOOL_DIR": str(UV_HOME / "tools"),
            "UV_PYTHON_INSTALL_DIR": str(UV_HOME / "python"), "UV_NO_CONFIG": "1"}


def uv_process_env(base: dict | None = None) -> dict[str, str]:
    """`base` (default: this process's environment) without any inherited
    UV_* variable, plus uv_env()."""
    base = os.environ if base is None else base
    return {**{k: v for k, v in base.items() if not k.startswith("UV_")}, **uv_env()}
_AUTH_URL = re.compile(r"https://accounts\.google\.com/[^\s)>\]\"']+")

_prepare = {"state": "idle", "detail": ""}      # idle | preparing | ready | failed


def _executable(path: Path | None) -> bool:
    return bool(path) and path.is_file() and os.access(path, os.X_OK)


def find_uvx() -> str:
    """Absolute path to uvx. A packaged app uses only the uvx signed into its bundle,
    and "" when that is missing: a uvx found on PATH or in an install folder is not
    Harbor's copy, and the server it starts is handed the Google sign-in. A source
    checkout falls back to PATH, then the usual install places (a GUI-launched
    backend's PATH usually lacks ~/.local/bin)."""
    if _linux():
        return _find_linux_uvx()
    if BUNDLED_UVX is not None:
        return str(BUNDLED_UVX) if _executable(BUNDLED_UVX) else ""
    found = shutil.which("uvx")
    if found:
        return found
    for candidate in _UVX_FALLBACKS:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return ""


def _find_linux_uvx() -> str:
    """The uvx shipped in Harbor's tree (<tree>/bin beside <tree>/backend), then one in
    Harbor's data folder, then PATH."""
    data = os.environ.get("XDG_DATA_HOME", "")
    share = Path(data) if os.path.isabs(data) else Path.home() / ".local" / "share"
    shipped = [_BACKEND.parent / "bin" / "uvx"] if _BACKEND.name == "backend" else []
    for path in (*shipped, share / "harbor" / "bin" / "uvx"):
        if _executable(path):
            return str(path)
    return shutil.which("uvx") or ""


NO_UV = "Google tools need the uv helper, which wasn't found on this computer. Install uv, then try again."


def built_without_uv() -> bool:
    """True when this packaged app was built with --no-uv, so it ships no uvx on purpose.

    The bundle's build-info.json records "uv": null for such a build (build-support/pipeline.py).
    A build-info with no "uv" key comes from before bundled uv, which shipped none either. When
    build-info cannot be read the bundle is damaged, so this is False and Harbor asks for a
    reinstall. A packaged app still never runs a uvx it did not ship."""
    if BUNDLED_UVX is None:
        return False
    try:
        info = json.loads((BUNDLED_UVX.parent.parent / "build-info.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(info, dict):
        return False
    return not info.get("uv")


def _read_file() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 — absent/malformed starts a fresh file
        return {}


def _write_file(data: dict) -> None:
    if _linux() and _plain_secret(data):
        raise OSError("a client secret is never written here")
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, indent=2)
        tmp.replace(CONFIG_PATH)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _plain_secret(data: dict) -> str:
    """The client secret Harbor's own entry holds in the open, or ""."""
    servers = data.get("servers")
    entry = servers.get(SERVER) if isinstance(servers, dict) else None
    env = entry.get("env") if isinstance(entry, dict) else None
    return str(env.get(_SECRET_ENV) or "") if isinstance(env, dict) else ""


def entry_client_id() -> str:
    """The OAuth client the server is set up with, or ""."""
    env = _entry().get("env")
    return str(env.get("GOOGLE_OAUTH_CLIENT_ID") or "") if isinstance(env, dict) else ""


def _entry() -> dict:
    servers = _read_file().get("servers")
    entry = servers.get(SERVER) if isinstance(servers, dict) else None
    return entry if isinstance(entry, dict) else {}


_warm_task: asyncio.Task | None = None
WARM_TIMEOUT_S = 300


async def _stop_proc(proc) -> None:
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            await asyncio.shield(proc.wait())
        except Exception:  # noqa: BLE001
            pass


async def _warm(uvx: str) -> None:
    """The first run of the pinned server downloads its packages, longer than the
    MCP client's 20s handshake budget, so fetch them before it is started."""
    _prepare.update(state="preparing", detail="Downloading the Google Workspace server…")
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            uvx, *_SERVER_ARGS, "--help", env=uv_process_env(),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(proc.communicate(), WARM_TIMEOUT_S)
        except asyncio.TimeoutError:
            # Without the kill the download runs on, and a Retry starts a second one.
            raise RuntimeError(f"the download took longer than {WARM_TIMEOUT_S // 60} minutes") from None
        if proc.returncode:
            if _linux():
                raise RuntimeError("the download failed; check your connection, then try again")
            raise RuntimeError(err.decode(errors="replace").strip().splitlines()[-1][:200]
                               if err.strip() else f"exit {proc.returncode}")
    except asyncio.CancelledError:
        await _stop_proc(proc)
        raise
    except Exception as exc:  # noqa: BLE001
        await _stop_proc(proc)
        _prepare.update(state="failed", detail=f"Couldn't fetch workspace-mcp: {exc}"[:240])
        return
    try:
        await manager.reload()
    except Exception as exc:  # noqa: BLE001
        _prepare.update(state="failed", detail=f"Couldn't start workspace-mcp: {exc}"[:240])
        return
    _prepare.update(state="ready", detail="")


def _start_warm(uvx: str) -> None:
    """One warm-up at a time, kept referenced so it can't be collected mid-run; a newer
    configuration replaces a run still going."""
    global _warm_task
    if _warm_task is not None and not _warm_task.done():
        _warm_task.cancel()
    _warm_task = asyncio.create_task(_warm(uvx))


def _cancel_warm() -> None:
    global _warm_task
    if _warm_task is not None and not _warm_task.done():
        _warm_task.cancel()
    _warm_task = None


async def enable(client_id: str, client_secret: str, email: str, tier: str = "core",
                 client_source: str = "user") -> dict:
    uvx = find_uvx()
    if _linux() and (reason := unavailable() or ("" if uvx else NO_UV)):
        return {"ok": False, "error": reason}
    if not uvx and BUNDLED_UVX is not None and built_without_uv():
        return {"ok": False, "error": "This build of Harbor was made without uv, so it "
                                      "has no Google tools."}
    if not uvx and BUNDLED_UVX is not None:
        return {"ok": False, "error": "Harbor's copy of uv is missing from the app. "
                                      "Reinstall Harbor, then connect Google again."}
    if not uvx:
        return {"ok": False, "error": "uv isn't installed (needed to run the Google Workspace "
                                      "server). Install it with: brew install uv"}
    client_id = client_id.strip()
    if not client_id:
        return {"ok": False, "error": "client_id is required"}
    if tier not in TIERS:
        tier = "core"
    data = _read_file()
    servers = data.get("servers") if isinstance(data.get("servers"), dict) else {}
    previous = _entry().get("env") or {}
    same_client = previous.get("GOOGLE_OAUTH_CLIENT_ID") == client_id
    if _linux():
        return await _enable_linux(uvx, client_id, client_secret.strip(), tier, client_source)
    secret = client_secret.strip() or (previous.get("GOOGLE_OAUTH_CLIENT_SECRET", "") if same_client else "")
    if not secret:
        return {"ok": False, "error": "Enter the client secret that belongs to this OAuth client ID. Saved settings were kept."}
    env = {"GOOGLE_OAUTH_CLIENT_ID": client_id, "GOOGLE_OAUTH_CLIENT_SECRET": secret,
           "WORKSPACE_MCP_CREDENTIALS_DIR": str(CREDENTIALS_DIR), **uv_env()}
    servers[SERVER] = {"command": uvx, "args": [*_SERVER_ARGS, "--tool-tier", tier],
                       "env": env, "enabled": True,
                       # The MCP client drops inherited UV_* before applying env.
                       "env_clear_prefixes": ["UV_"],
                       CLIENT_SOURCE_KEY: "builtin" if client_source == "builtin" else "user",
                       "trusted_read_only": TRUSTED_READ_ONLY}
    data["servers"] = servers
    _write_file(data)
    _start_warm(uvx)
    return {"ok": True, "state": "preparing"}


async def _enable_linux(uvx: str, client_id: str, secret: str, tier: str, client_source: str) -> dict:
    """enable() where the client secret goes to the password store before mcp.json is written."""
    from service import gmail_source
    try:
        if secret:
            await asyncio.to_thread(gmail_source.store_client_secret, client_id, secret)
        elif not await asyncio.to_thread(gmail_source.saved_client_secret, client_id):
            return {"ok": False, "error": "Enter the client secret that belongs to this OAuth client ID. "
                                          "Saved settings were kept."}
    except gmail_source.GmailError as exc:
        return {"ok": False, "error": str(exc)}
    data = _read_file()                         # after the waits: the newest file
    servers = data["servers"] if isinstance(data.get("servers"), dict) else {}
    servers[SERVER] = {"command": uvx, "args": [*_SERVER_ARGS, "--tool-tier", tier],
                       "env": _linux_env({"GOOGLE_OAUTH_CLIENT_ID": client_id}), "enabled": True,
                       "env_clear_prefixes": ["UV_"], SECRET_STORE_KEY: "keyring",
                       CLIENT_SOURCE_KEY: "builtin" if client_source == "builtin" else "user",
                       "trusted_read_only": TRUSTED_READ_ONLY}
    data["servers"] = servers
    _write_file(data)
    _start_warm(uvx)
    return {"ok": True, "state": "preparing"}


def _linux_env(env: dict) -> dict:
    """The entry's environment: no secret, and the server's sign-ins and log (which names
    accounts) in the folder that goes when it stops."""
    env = {k: v for k, v in env.items() if k not in (_SECRET_ENV, "USER_GOOGLE_EMAIL")}
    return {**env, "WORKSPACE_MCP_CREDENTIALS_DIR": str(_creds()),
            "WORKSPACE_MCP_LOG_DIR": str(_creds().with_name("logs")), **uv_env()}


async def disable() -> dict:
    _cancel_warm()
    client_id = entry_client_id() if _linux() else ""
    data = _read_file()
    if isinstance(data.get("servers"), dict) and SERVER in data["servers"]:
        del data["servers"][SERVER]
        _write_file(data)
        if client_id:
            from service import gmail_source
            gmail_source.forget_client_secret(client_id)
    _prepare.update(state="idle", detail="")
    await manager.reload()
    return {"ok": True}


def status() -> dict:
    entry = _entry()
    env = entry.get("env") or {}
    live = next((s for s in manager.status()["servers"] if s["name"] == SERVER), None)
    try:
        accounts = enabled_accounts()
    except Exception:  # noqa: BLE001
        accounts = []
    client_id = env.get("GOOGLE_OAUTH_CLIENT_ID", "")
    builtin = _entry_is_builtin(entry)
    return {"configured": bool(entry), "email": accounts[0] if accounts else "",
            "accounts": accounts,
            # Only the user's own client id is shown; the built-in one is named
            # by its source. No secret is ever returned.
            "client_id": "" if builtin else client_id,
            "client_source": "builtin" if builtin else "user" if client_id else "none",
            "has_secret": bool(env.get("GOOGLE_OAUTH_CLIENT_SECRET") or _linux() and entry.get(SECRET_STORE_KEY)),
            "uvx": bool(find_uvx()),
            "prepare": dict(_prepare),
            "running": bool(live and live["running"]),
            "error": (live or {}).get("error", ""),
            "tools": len((live or {}).get("tools", []))}


def _entry_is_builtin(entry: dict) -> bool:
    """Set up with the built-in client: by its tag, or (an entry written
    before the tag) by matching the client this build ships."""
    tag = entry.get(CLIENT_SOURCE_KEY)
    if tag in ("builtin", "user"):
        return tag == "builtin"
    client_id = (entry.get("env") or {}).get("GOOGLE_OAUTH_CLIENT_ID", "")
    from service import gmail_source
    return bool(client_id) and client_id == gmail_source.builtin_client()[0]


def saved_credentials() -> tuple[str, str]:
    """(client_id, client_secret) of the user's own client saved by the
    Workspace setup, so the two Google paths share one OAuth client entry
    instead of asking twice. ("", "") when it was set up with the built-in
    client, so a built-in id is never mistaken for the user's own."""
    entry = _entry()
    if _entry_is_builtin(entry):
        return "", ""
    env = entry.get("env") or {}
    if _linux():
        from service import gmail_source
        client_id = entry_client_id()
        return client_id, gmail_source.saved_client_secret(client_id)
    return env.get("GOOGLE_OAUTH_CLIENT_ID", ""), env.get("GOOGLE_OAUTH_CLIENT_SECRET", "")


def _auth_arguments(schema: dict, email: str) -> dict:
    args: dict = {}
    for prop in (schema or {}).get("properties", {}):
        low = prop.lower()
        if "email" in low:
            args[prop] = email
        elif "service" in low:
            args[prop] = "gmail"
    return args


async def signin(email: str) -> dict:
    """Ask the server for its Google consent link (it also serves the callback)."""
    if _linux():
        return {"ok": False, "error": "Reconnect in Settings to change what this account shares with Harbor."}
    server = manager.servers.get(SERVER)
    if not server or not server.running:
        return {"ok": False, "error": "The Google Workspace server isn't running yet."}
    spec = next((t for t in server.tools if t.get("name") == "start_google_auth"), None)
    if not spec:
        return {"ok": False, "error": "This server version has no sign-in tool; "
                                      "ask Harbor to check your Gmail and it will prompt you."}
    email = email.strip() or (_entry().get("env") or {}).get("USER_GOOGLE_EMAIL", "")
    if not email:
        return {"ok": False, "error": "Enter your Google email first."}
    try:
        text = await server.call_tool("start_google_auth",
                                      _auth_arguments(spec.get("inputSchema") or {}, email))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
    match = _AUTH_URL.search(text)
    if not match:
        return {"ok": False, "error": text[:240] or "No sign-in link returned."}
    return {"ok": True, "auth_url": match.group(0)}


# --- accounts: which connected Google accounts the Workspace tools may use ------

def _pinned_args(args) -> list[str]:
    """An entry's arguments with the server pinned to PACKAGE: an unpinned
    `workspace-mcp …` (or another version) keeps only its own flags."""
    args = [str(a) for a in args] if isinstance(args, list) else []
    while len(args) >= 2 and args[0] in _UVX_OPTIONS:
        args = args[2:]
    if args[:1] and args[0].split("@")[0].split("==")[0] == "workspace-mcp":
        args = args[1:]
    return [*_SERVER_ARGS, *(args or ["--tool-tier", "core"])]


def ensure_env() -> bool:
    """Point an existing server entry at Harbor's credentials folder, drop a
    fixed USER_GOOGLE_EMAIL (the account now comes from the user's choice), and
    pin an entry written before PACKAGE was. Harbor's own uvx entry also gets
    Harbor's uv dirs; in a packaged app it always names the bundle's uvx, even
    when that file is missing (it fails closed, never falls back to PATH). Only
    a source checkout keeps a uvx from PATH. True when mcp.json changed and
    the server needs a reload."""
    if _linux():
        return _ensure_linux_env()
    data = _read_file()
    entry = (data.get("servers") or {}).get(SERVER) if isinstance(data.get("servers"), dict) else None
    if not isinstance(entry, dict):
        return False
    own = Path(str(entry.get("command") or "uvx")).name == "uvx"
    env = dict(entry.get("env") or {})
    wanted = {**env, "WORKSPACE_MCP_CREDENTIALS_DIR": str(CREDENTIALS_DIR), **(uv_env() if own else {})}
    wanted.pop("USER_GOOGLE_EMAIL", None)
    listed = entry.get("trusted_read_only")
    trusted = (sorted(set(listed) | set(TRUSTED_READ_ONLY))
               if isinstance(listed, list) and all(isinstance(n, str) for n in listed)
               else list(TRUSTED_READ_ONLY))
    # Only Harbor's own uvx entry is re-pinned; a hand-written one is left alone.
    pinned = _pinned_args(entry.get("args")) if own else entry.get("args")
    # In a packaged app, Harbor's uvx entry always names the bundle's uvx (find_uvx).
    command = str(BUNDLED_UVX) if own and BUNDLED_UVX is not None else entry.get("command")
    clear = ["UV_"] if own else entry.get("env_clear_prefixes")
    if (wanted == env and trusted == listed and pinned == entry.get("args")
            and command == entry.get("command") and clear == entry.get("env_clear_prefixes")):
        return False
    if clear is not None:
        entry["env_clear_prefixes"] = clear
    entry["env"] = wanted
    entry["trusted_read_only"] = trusted
    entry["args"] = pinned
    if command is not None:
        entry["command"] = command
    _write_file(data)
    return True


def _ensure_linux_env() -> bool:
    """ensure_env for Linux. A client secret an older entry holds is moved to the password
    store first, on a worker when called on the event loop; the entry keeps it, and the
    server doesn't start, until the store has read it back."""
    data = _read_file()
    entry = (data.get("servers") or {}).get(SERVER) if isinstance(data.get("servers"), dict) else None
    if not isinstance(entry, dict):
        return False
    if _plain_secret(data):
        from service.config import google_tokens
        if google_tokens.on_loop():
            threading.Thread(target=_move_client_secret, name="google-client-secret", daemon=True).start()
            return False
        return _move_client_secret()
    return _rewrite_linux_entry(data, entry)


def _rewrite_linux_entry(data: dict, entry: dict) -> bool:
    before = json.dumps(entry, sort_keys=True)
    if Path(str(entry.get("command") or "uvx")).name == "uvx":
        entry["command"] = find_uvx() or entry.get("command") or "uvx"
        entry["args"] = _pinned_args(entry.get("args"))
        entry["env_clear_prefixes"] = ["UV_"]
    entry["env"] = _linux_env(entry.get("env") if isinstance(entry.get("env"), dict) else {})
    entry["trusted_read_only"] = list(TRUSTED_READ_ONLY)
    if json.dumps(entry, sort_keys=True) == before:
        return False
    _write_file(data)
    return True


def _move_client_secret() -> bool:
    """The entry's client secret into the password store, then out of mcp.json. False, with
    the file as it was but private, when the store can't take it. Blocks."""
    from service import gmail_source
    secret, client_id = _plain_secret(_read_file()), entry_client_id()
    if not secret:
        return False
    gmail_source.make_private(CONFIG_PATH)
    try:
        if client_id:                           # a secret of no client is of no use to anyone
            gmail_source.store_client_secret(client_id, secret)
        data = _read_file()
        entry = (data.get("servers") or {}).get(SERVER)
        if not isinstance(entry, dict) or _plain_secret(data) != secret or entry_client_id() != client_id:
            return False                        # changed meanwhile: the next start moves it
        entry["env"].pop(_SECRET_ENV, None)
        entry[SECRET_STORE_KEY] = "keyring"
        return _rewrite_linux_entry(data, entry)
    except (gmail_source.GmailError, OSError) as exc:
        print(f"[google_workspace] the client secret could not be moved: {type(exc).__name__}", flush=True)
        return False


def credentials_path(email: str) -> Path:
    return _creds() / f"{email.strip().lower()}.json"


# The server's credential files live only while the server runs. workspace-mcp
# reads its sign-ins from files (WORKSPACE_MCP_CREDENTIALS_DIR), not from the
# Keychain, so the refresh tokens are written there when it starts, from the
# account store (whose tokens live in the Keychain), and removed when it stops
# or its process ends; the next start sweeps any a crash left behind. The server
# also writes to them (a refreshed token, scopes it added on demand), so before
# a file goes, what changed is folded back into the account store, but only
# when it is newer than what is stored and within what the user allows
# (_collect_server_changes).
#
# Beside the folder, never in it (the server reads the folder), Harbor records the
# fingerprint (google_tokens.fingerprint, never the token) of the token it wrote
# for each account: "credentials.written". A file's token is newer only while
# the stored token is still the one written; after a sign-in since, in either
# app, the file is stale.
def _written_path() -> Path:
    return _creds().with_name(_creds().name + ".written")


def _read_written() -> dict[str, str]:
    data = _read_private(_written_path()) or {}
    accounts = data.get("accounts")
    if not isinstance(accounts, dict):
        return {}
    return {str(email).lower(): value for email, value in accounts.items() if isinstance(value, str)}


def _save_written(written: dict[str, str]) -> None:
    path = _written_path()
    if not written:
        path.unlink(missing_ok=True)
        return
    _private_dir()
    tmp = path.with_name(path.name + ".tmp")
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump({"accounts": written}, handle)
    tmp.replace(path)


def _write_credentials(email: str, item: dict) -> None:
    from service.config import google_tokens
    _private_dir()
    if _linux():
        item = _linux_credentials(item)
    written = _read_written()
    written[email] = google_tokens.fingerprint(str(item.get("refresh_token") or ""))
    _save_written(written)
    path = credentials_path(email)
    tmp = path.with_suffix(".tmp")
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump({"token": None, "refresh_token": item.get("refresh_token", ""),
                   "token_uri": TOKEN_URI, "client_id": item.get("client_id", ""),
                   "client_secret": item.get("client_secret", ""),
                   "scopes": [s for s in (item.get("scopes") or []) if s not in HARBOR_ONLY_SCOPES],
                   "expiry": None}, handle)
    tmp.replace(path)


def _private_dir() -> None:
    if _linux():
        _linux_private_dir()
        return
    CREDENTIALS_DIR.mkdir(parents=True, exist_ok=True)
    for folder in (CREDENTIALS_DIR.parent, CREDENTIALS_DIR):
        info = os.lstat(folder)
        if not os.path.isdir(folder) or os.path.islink(folder) or info.st_uid != os.getuid():
            raise OSError(f"{folder} is not a private folder of this user's")
        os.chmod(folder, 0o700, follow_symlinks=False)


def _linux_private_dir() -> None:
    """Each folder from the session's own down, 0700 and this user's, never through a link."""
    import stat
    folder = _server_dir()                      # OSError without a private folder in memory
    base = folder.parents[2]
    for path in (*reversed([p for p in folder.parents if p != base and base in p.parents]), folder,
                 folder / "credentials"):
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise OSError("the session's private folder is not this user's")
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.chmod(path, 0o700)               # a real folder, inside one only this user can change


def _sweep_linux() -> None:
    """Remove everything written for the server: its folder in this session, and what an older
    build left under Harbor's own folder. Nothing in it is kept: the server there can only
    have refreshed an access token."""
    folders = [CREDENTIALS_DIR]
    if _session_dir() is not None:
        folders += [_creds(), _creds().with_name("logs")]
    for folder in folders:
        folder.with_name(folder.name + ".written").unlink(missing_ok=True)
        if folder.is_symlink() or not folder.is_dir():
            continue
        for path in folder.iterdir():
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass


def _linux_credentials(item: dict) -> dict:
    """The account as the server may see it: none of the scopes that send or change things,
    so the access tokens it asks for can't either."""
    from service import gmail_source
    scopes = [s for s in (item.get("scopes") or []) if s not in gmail_source.ACCESS_SCOPES["full"]]
    return {**item, "scopes": scopes}


def _read_private(path: Path) -> dict | None:
    """One credential file the server may have rewritten; never through a link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        import stat as _stat
        if not _stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    return data if isinstance(data, dict) else None


def _collect_server_changes() -> set[str]:
    """Fold what the server wrote into the account store (and so into the
    Keychain), only where it is newer and allowed. Values are compared, never
    logged. A file is discarded (not adopted) when:
    - Harbor has no record of writing it;
    - its token differs from the stored one while the stored one is no longer
      the token Harbor wrote (a newer sign-in since: the file is stale);
    - it lists a consent scope (Gmail, Calendar, the read-only Workspace ones)
      the account's current grant lacks: a reconnect unticked it.
    Scopes outside the consent set (writes the server asked for on demand) are
    added. Returns the accounts whose file can't be judged yet: gmail.json still
    names the account but its token can't be read right now (at startup, on the
    event loop). Their files are kept for a later read instead of discarded."""
    if not CREDENTIALS_DIR.is_dir():
        return set()
    from service import gmail_source
    from service.config import google_tokens
    current = gmail_source.connected_accounts()
    named = gmail_source.named_accounts()
    written = _read_written()
    consent = set(gmail_source.CONSENT_SCOPES) | set(WORKSPACE_SCOPES) | set(HARBOR_ONLY_SCOPES)
    updates: dict[str, dict] = {}
    undecided: set[str] = set()
    for path in CREDENTIALS_DIR.glob("*.json"):
        email = path.stem.lower()
        item = current.get(email)
        base = written.get(email)
        if item is None:
            if email in named and base:
                undecided.add(email)
            continue
        data = _read_private(path)
        if data is None or not base:
            continue
        token = data.get("refresh_token")
        stored = str(item.get("refresh_token") or "")
        if not isinstance(token, str) or not token:
            continue
        if token != stored and google_tokens.fingerprint(stored) != base:
            continue                       # a newer sign-in since: stale
        raw = data.get("scopes")
        scopes = [s for s in raw if isinstance(s, str)] if isinstance(raw, list) else []
        granted = gmail_source.granted_scopes(email, item)
        if any(s in consent and s not in granted for s in scopes):
            continue                       # broader than the user's current grant
        change: dict = {}
        if token != stored:
            change["refresh_token"] = token
        added = [s for s in dict.fromkeys(scopes) if s not in granted]
        if added:
            change["scopes"] = list(item.get("scopes") or sorted(granted)) + added
        if change:
            updates[email] = change
    if updates:
        gmail_source.adopt_workspace_updates(updates)
    return undecided


def _clear_credentials(keep: set[str] | frozenset[str] = frozenset()) -> None:
    """Remove the server's files, except those of `keep` (not judged yet), and
    the record of what was written for them."""
    written = _read_written()
    if CREDENTIALS_DIR.is_dir() and not CREDENTIALS_DIR.is_symlink():
        for path in CREDENTIALS_DIR.iterdir():
            if (path.is_file() or path.is_symlink()) and not (
                    path.suffix == ".json" and path.stem.lower() in keep and not path.is_symlink()):
                path.unlink(missing_ok=True)
        try:
            CREDENTIALS_DIR.rmdir()
        except OSError:
            pass
    left = {email: value for email, value in written.items() if email in keep}
    if left != written:
        _save_written(left)


def _server_live() -> bool:
    server = manager.servers.get(SERVER)
    return bool(server is not None and server.running)


def start_server_credentials() -> None:
    """Before the server starts: keep what a crashed run changed (when newer),
    sweep its files (even one not judged: the server must not get a stale one),
    then write a fresh file for each switched-on account."""
    if _linux():
        _sweep_linux()
        if _plain_secret(_read_file()):
            _move_client_secret()
            if _plain_secret(_read_file()):
                raise OSError("the client secret is not in the password store yet")
        _private_dir()
    else:
        _collect_server_changes()
        _clear_credentials()
    from service import gmail_source
    accounts = gmail_source.connected_accounts()
    for email, item in accounts.items():
        if item.get("workspace"):
            _write_credentials(email.lower(), item)


def stop_server_credentials() -> None:
    """After the server stops or dies: keep what it changed, then remove its files
    (one whose token can't be read right now waits for the next sweep)."""
    if _linux():
        _sweep_linux()
        return
    _clear_credentials(_collect_server_changes())


def sync_credentials(accounts: dict[str, dict], *, refresh: tuple[str, ...] = ()) -> None:
    """Make the credentials folder match the switched-on connected accounts.

    Only while the server runs: then a file the server holds is kept (it may
    carry scopes the server added on demand) unless the account just signed in
    again (`refresh`), and accounts switched off or gone lose their file. While
    it isn't running there are no files at all: what a crashed run left is
    folded back and swept."""
    if not _server_live():
        if _linux():
            _sweep_linux()
            return
        _clear_credentials(_collect_server_changes())
        return
    wanted = {email.lower(): item for email, item in accounts.items() if item.get("workspace")}
    for email, item in wanted.items():
        if email in refresh or not credentials_path(email).exists():
            _write_credentials(email, item)
    if _creds().is_dir():
        for path in _creds().glob("*.json"):
            if path.stem.lower() not in wanted:
                path.unlink(missing_ok=True)
        written = _read_written()
        if set(written) - set(wanted):
            _save_written({email: value for email, value in written.items() if email in wanted})


def enabled_accounts() -> list[str]:
    from service import gmail_source
    return sorted(email for email, item in gmail_source.connected_accounts().items()
                  if item.get("workspace"))


def has_full_scopes(email: str, item: dict) -> bool:
    try:
        scopes = json.loads(credentials_path(email).read_text()).get("scopes") or []
    except Exception:  # noqa: BLE001 — no file yet: judge by the sign-in itself
        scopes = item.get("scopes") or []
    return FULL_SCOPE in scopes


def route_arguments(schema: dict, args: dict) -> dict | str:
    """Confine a Workspace tool call to an account the user switched on.

    Returns the arguments to send, or a message explaining the refusal. A call
    that names no account (or one that isn't switched on) goes to the only
    switched-on account when there is exactly one."""
    if "user_google_email" not in ((schema or {}).get("properties") or {}):
        return args
    allowed = enabled_accounts()
    if not allowed:
        return ("(no Google account is connected for Google tools. "
                + ("Connect one in Settings.)" if _linux() else "Connect one in Settings ▸ Privacy.)"))
    asked = str(args.get("user_google_email") or "").strip().lower()
    if asked in allowed:
        return {**args, "user_google_email": asked}
    if len(allowed) == 1:
        return {**args, "user_google_email": allowed[0]}
    return ("(choose which Google account to use: " + ", ".join(allowed)
            + ". Pass it as user_google_email.)")

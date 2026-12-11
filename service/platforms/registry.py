"""The registered platform adapters, and the things done to all of them.

Each platform module (whatsapp.py, slack.py, discord.py) exposes ADAPTER; this
module is the only place that lists them. A platform builder replaces its own
module and never edits this one.
"""
from __future__ import annotations

import asyncio
import importlib
from dataclasses import replace

from service import hostplatform
from service.platforms.base import PLATFORM_IDS, AdapterStatus, PlatformAdapter, chat_app_names, words

# The chat tools (service/tools/chat_tools.py, action_tools.send_chat). With no
# platform connected they are not offered to the model at all.
CHAT_TOOL_NAMES = ("view_chats", "send_chat")
NOT_CONNECTED_REASON = words(f"No chat app is connected. Connect {chat_app_names()} in "
                             "Harbor's notch › Settings › Apps.")

_adapters: dict[str, PlatformAdapter] = {}


def adapters() -> dict[str, PlatformAdapter]:
    if not _adapters:
        for pid in PLATFORM_IDS:
            module = importlib.import_module(f"service.platforms.{pid}")
            adapter = getattr(module, "ADAPTER")
            if not isinstance(adapter, PlatformAdapter) or adapter.id != pid:
                raise TypeError(f"service.platforms.{pid}.ADAPTER is not a {pid} PlatformAdapter")
            _adapters[pid] = adapter
    return _adapters


def get(platform: str) -> PlatformAdapter | None:
    return adapters().get(str(platform or "").strip().lower())


# Why reconnecting at service start didn't work, by platform (reconnect_saved).
# Shown as the platform's status while it stays disconnected; cleared by the next
# connect or disconnect from Settings.
_reconnect_problems: dict[str, str] = {}
RECONNECT_TIMEOUT_S = 30.0


def status(platform: str) -> AdapterStatus:
    adapter = get(platform)
    if adapter is None:
        return AdapterStatus()
    try:
        result = adapter.status()
    except Exception:  # noqa: BLE001 - a broken adapter reads as not connected
        return AdapterStatus(state="error", detail=f"{adapter.label} couldn't report its status.")
    if not isinstance(result, AdapterStatus):
        result = AdapterStatus()
    problem = _reconnect_problems.get(adapter.id)
    if problem and not result.connected and result.state != "error":
        return AdapterStatus(state="error", detail=words(problem), account_label=result.account_label)
    if result.detail != (detail := words(result.detail)):
        result = replace(result, detail=detail)
    return result


def clear_reconnect_problem(platform: str) -> None:
    _reconnect_problems.pop(str(platform or "").strip().lower(), None)


def _saved_required_token(adapter: PlatformAdapter) -> bool:
    """Whether the Keychain holds a required token for this platform (blocking:
    runs /usr/bin/security without reading the secret)."""
    from service.platforms import credentials
    required = [f.account for f in adapter.setup.fields if not f.optional] or credentials.accounts_for(adapter.id)
    return any(credentials.has_token(account) for account in required)


async def reconnect_saved(platform: str) -> bool:
    """At service start: connect a token platform whose token is saved, once.
    Never raises and never retries; a failure is kept as the platform's status."""
    adapter = get(platform)
    if adapter is None or adapter.capabilities.native_reader or status(platform).connected:
        return False
    try:
        if not await asyncio.to_thread(_saved_required_token, adapter):
            return False
        result = await asyncio.wait_for(adapter.connect(), RECONNECT_TIMEOUT_S)
    except asyncio.TimeoutError:
        _reconnect_problems[adapter.id] = (f"{adapter.label} didn't answer when Harbor started. "
                                           "Open Settings › Apps to connect again.")
        return False
    except Exception:  # noqa: BLE001 - never echo an adapter's error text (it may hold a token)
        _reconnect_problems[adapter.id] = (f"Harbor couldn't reconnect {adapter.label} when it started. "
                                           "Open Settings › Apps to connect again.")
        return False
    if isinstance(result, AdapterStatus) and result.connected:
        clear_reconnect_problem(adapter.id)
        return True
    if not (isinstance(result, AdapterStatus) and result.detail):
        _reconnect_problems[adapter.id] = (f"Harbor couldn't reconnect {adapter.label} when it started. "
                                           "Open Settings › Apps to connect again.")
    return False


def connected_ids() -> list[str]:
    return [pid for pid in adapters() if status(pid).connected]


def sync_tool_availability() -> str:
    """Hide or restore the chat tools: hidden (unavailable_reason set) while no
    platform is connected, so the model is never offered them. Returns the reason."""
    from service.tools.registry import REGISTRY
    reason = "" if connected_ids() else NOT_CONNECTED_REASON
    for name in CHAT_TOOL_NAMES:
        tool = REGISTRY.get(name)
        if tool is not None:
            tool.unavailable_reason = reason
    return reason


def label(platform: str) -> str:
    adapter = get(platform)
    return adapter.label if adapter else str(platform)


def resolve_app(app: str) -> PlatformAdapter | None:
    """The adapter the person meant: an id or a label, any case."""
    wanted = " ".join(str(app or "").split()).casefold()
    for adapter in adapters().values():
        if wanted in {adapter.id, adapter.label.casefold()}:
            return adapter
    return None


# -- listeners ----------------------------------------------------------------

def _sink(message) -> None:
    from service.platforms import store
    try:
        store.add(message)
    except Exception:  # noqa: BLE001 - one bad record never stops a listener
        pass


async def start_listener(platform: str) -> None:
    adapter = get(platform)
    if adapter is None or adapter.capabilities.native_reader or not status(platform).connected:
        return
    try:
        await adapter.start_listener(_sink)
    except Exception:  # noqa: BLE001 - reported through the adapter's status
        pass


async def stop_listener(platform: str) -> None:
    adapter = get(platform)
    if adapter is None:
        return
    try:
        await adapter.stop_listener()
    except Exception:  # noqa: BLE001
        pass


async def start_all() -> None:
    """At service start (a background task in main.py's lifespan): reconnect token
    platforms whose token is saved, once each, then set tool availability and
    start the listeners of the connected ones."""
    if "whatsapp" not in PLATFORM_IDS:
        from service.platforms import whatsapp
        await asyncio.to_thread(whatsapp.erase_left_over)
    if hostplatform.IS_LINUX:
        _reconnect_on_unlock(asyncio.get_running_loop())
    await _connect_saved()


async def _connect_saved() -> None:
    sync_tool_availability()
    await asyncio.gather(*(reconnect_saved(pid) for pid in adapters()), return_exceptions=True)
    sync_tool_availability()
    await asyncio.gather(*(start_listener(pid) for pid in adapters()), return_exceptions=True)


def _reconnect_on_unlock(loop: asyncio.AbstractEventLoop) -> None:
    """Linux: a keyring that was locked when Harbor started hides the saved tokens, so once
    it is unlocked they are looked for again. An app already connected is left alone."""
    from service.linux import secrets
    from service.platforms import credentials
    tasks: set[asyncio.Task] = set()

    def begin() -> None:
        task = loop.create_task(_connect_saved())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def unlocked() -> None:
        credentials.forget()
        if not loop.is_closed():
            loop.call_soon_threadsafe(begin)
    secrets.on_change(unlocked)


async def stop_all() -> None:
    await asyncio.gather(*(stop_listener(pid) for pid in adapters()), return_exceptions=True)
    from service.platforms import store
    store.flush()

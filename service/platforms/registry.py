"""The registered platform adapters, and the things done to all of them.

Each platform module (whatsapp.py, slack.py, discord.py) exposes ADAPTER; this
module is the only place that lists them. A platform builder replaces its own
module and never edits this one.
"""
from __future__ import annotations

import asyncio
import importlib

from service.platforms.base import PLATFORM_IDS, AdapterStatus, PlatformAdapter

# The chat tools (service/tools/chat_tools.py, action_tools.send_chat). With no
# platform connected they are not offered to the model at all.
CHAT_TOOL_NAMES = ("view_chats", "send_chat")
NOT_CONNECTED_REASON = ("No chat app is connected. Connect WhatsApp, Slack or Discord in "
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


def status(platform: str) -> AdapterStatus:
    adapter = get(platform)
    if adapter is None:
        return AdapterStatus()
    try:
        result = adapter.status()
    except Exception:  # noqa: BLE001 - a broken adapter reads as not connected
        return AdapterStatus(state="error", detail=f"{adapter.label} couldn't report its status.")
    return result if isinstance(result, AdapterStatus) else AdapterStatus()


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
    """At service start: set tool availability, start listeners of connected platforms."""
    sync_tool_availability()
    await asyncio.gather(*(start_listener(pid) for pid in adapters()), return_exceptions=True)


async def stop_all() -> None:
    await asyncio.gather(*(stop_listener(pid) for pid in adapters()), return_exceptions=True)
    from service.platforms import store
    store.flush()
